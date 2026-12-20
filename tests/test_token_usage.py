import copy
import errno
import io
import json
import math
import os
import tempfile
import types
import unittest
from contextlib import redirect_stderr
from datetime import datetime, timedelta, timezone
from unittest import mock

from clocwork import analyse as an
from clocwork import cli, paths
from clocwork import sources as src
from clocwork import tokens as tu
from clocwork import ui
from tests.test_sources import TIE_DAY, make_repo, quiet_commit_session, turn, write_transcripts
from tests.ui_recorder import Recorder


C = {"input": 1, "output": 2, "cache_read": 3, "cache_write": 4}


def entry(output, model="claude-opus-5"):
    """One source's record for one day."""
    return {"turns": 1, "models": {model: {"unrecorded": {
        "turns": 1, "input": 0, "output": output, "cache_read": 0, "cache_write": 0}}}}


# What a version 1 or 2 archive holds: a model's four counters, no efforts.
V2_DAY = {"turns": 7, "models": {"claude-opus-4-8": {"input": 1, "output": 2, "cache_read": 3, "cache_write": 4},
                                   "claude-haiku-4-5": {"input": 5, "output": 6, "cache_read": 7, "cache_write": 8}}}


def v3_record():
    """A sound version 3 record with one tie, for a test to damage."""
    return {"turns": 1,
            "models": {"m": {"high": {"turns": 1, "input": 1, "output": 2, "cache_read": 3, "cache_write": 4,
                                      "write_5m": 4}}},
            "commits": {"abc123": {"at": 1780000000,
                                   "models": {"m": {"high": {"input": 1, "output": 2, "cache_read": 0,
                                                             "cache_write": 0}}}}}}


# A dated model id with a suffix, longer than reprlib's 30 characters.
LONG_MODEL = "claude-opus-4-5-20251101-thinking-extended"


def damaged(change):
    record = v3_record()
    change(record)
    return record


# Archives no writer of clocwork's makes, from a hand edit, a bad merge or a
# write cut short, that once gave a traceback (#126). Each is (what it is,
# the file's bytes).
DAMAGED_ARCHIVES = [(name, json.dumps(data).encode()) for name, data in [
    ("version 2, days a list", {"version": 2, "days": []}),
    ("version 2, a day a list", {"version": 2, "days": {"2026-08-06": []}}),
    ("version 2, a counter as text",
     {"version": 2, "days": {"2026-08-06": {"codex": {"turns": 1, "models": {"m": dict(C, input="1")}}}}}),
    ("version 3, a record shaped like version 2",
     {"version": 3, "days": {"2026-08-06": {"codex": {"turns": 1, **C}}}}),
    ("version 3, a tie with no models",
     {"version": 3, "days": {"2026-08-06": {"codex": damaged(lambda r: r["commits"]["abc123"].pop("models"))}}}),
    ("not an object", []),
    # A key is named in the error as written, but this one would split it.
    ("version 3, a newline in a date", {"version": 3, "days": {"2026-08-06\nX": {"codex": {"turns": 1}}}}),
    ("version 3, a version that is a long list", {"version": list(range(100_000)), "days": {}}),
]] + [
    ("cut short", b'{"version": 3, "days": {"2026-'),
    ("not UTF-8", b'{"version": 3, "days": {"\xff": {}}}'),
    ("nested past the recursion limit", b"[" * 200_000),
]


def old_day(output, model="claude-opus-5"):
    """One day of a version 1 or 2 archive, with `output` tokens."""
    return {"turns": 1, "models": {model: {"input": 0, "output": output, "cache_read": 0, "cache_write": 0}}}


def unwritable(output):
    """A record that passes the shrink guard (it holds `output` tokens) and then
    fails while it is written, because one bucket carries a value JSON cannot."""
    day = entry(output)
    day["models"]["claude-opus-5"]["unrecorded"]["note"] = object()
    return day


def tied(output, *ties):
    """One source's record of `output` tokens, with an entry in its commits for
    each (hash, tokens) of `ties`."""
    days = {}
    tu.record(days, "d", "m", tu.additive(output=output), effort="high")
    for commit, tokens in ties:
        tu.record_commit(days, "d", commit, 1, "m", tu.additive(output=tokens), effort="high")
    return days["d"]


def claude_only(projects):
    """Homes that point Claude Code at `projects` and every other agent at
    nothing, so the machine's own logs never reach a test."""
    return {s.KEY: [] for s in src.SOURCES} | {"claude-code": [projects]}


class TestConversion(unittest.TestCase):
    def test_a_version_2_record_keeps_every_count_under_unrecorded(self):
        days = tu.convert(2, {"2026-08-06": {"claude-code": V2_DAY, "codex": V2_DAY}})
        rec = days["2026-08-06"]["codex"]
        self.assertEqual(rec["turns"], 7)
        self.assertEqual(rec["models"]["claude-opus-4-8"], {"unrecorded": {"input": 1, "output": 2, "cache_read": 3, "cache_write": 4}})
        self.assertEqual(tu.model_counts(rec), V2_DAY["models"])
        self.assertNotIn("commits", rec)

    def test_a_version_1_archive_is_claude_codes(self):
        self.assertEqual(tu.convert(1, {"2026-08-06": V2_DAY}), tu.convert(2, {"2026-08-06": {"claude-code": V2_DAY}}))

    def test_version_3_is_left_alone_and_others_are_refused(self):
        v3 = tu.convert(2, {"d": {"claude-code": V2_DAY}})
        self.assertEqual(tu.convert(3, v3), v3)
        # A version is an integer: 2.0 or true would pass by equality and name
        # a kept copy token_usage.v2.0.json or token_usage.vTrue.json.
        for version in (None, 0, 4, 99, 2.0, 3.0, True, "2"):
            with self.subTest(version=version), self.assertRaises(tu.ArchiveError):
                tu.convert(version, {"d": {"claude-code": V2_DAY}})

    def test_a_damaged_old_record_is_refused_naming_its_day_and_source(self):
        for damage in ("turns", "models", "input", "cache_write"):
            with self.subTest(damage=damage):
                record = copy.deepcopy(V2_DAY)
                if damage in record:
                    del record[damage]
                else:
                    del record["models"]["claude-haiku-4-5"][damage]
                for version, days in ((2, {"2026-08-06": {"codex": record}}), (1, {"2026-08-06": record})):
                    with self.assertRaises(tu.ArchiveError) as raised:
                        tu.convert(version, days)
                    message = str(raised.exception)
                    self.assertIn("2026-08-06", message)
                    self.assertIn("codex" if version == 2 else "claude-code", message)
                    self.assertIn(repr(damage), message)

    def test_an_old_record_of_the_wrong_shape_is_refused_naming_its_day_and_source(self):
        for record in ({"turns": 1, "models": {"m": 5}}, {"turns": 1, "models": ["m"]}, ["turns"]):
            with self.subTest(record=record), self.assertRaises(tu.ArchiveError) as raised:
                tu.convert(2, {"2026-08-06": {"codex": record}})
            self.assertIn("the codex record of 2026-08-06", str(raised.exception))

    def test_a_damaged_version_3_bucket_is_refused_naming_its_day_source_and_fault(self):
        # A record's own shape has tests of its own; these are the efforts
        # and buckets under a sound record, which readers index or add up
        # without asking.
        def bucket(r):
            return r["models"]["m"]["high"]

        def tied_bucket(r):
            return r["commits"]["abc123"]["models"]["m"]["high"]

        def long_model_lacking_output(r):
            r["models"] = {LONG_MODEL: r["models"].pop("m")}
            r["models"][LONG_MODEL]["high"].pop("output")

        at = "holds model 'm' at effort 'high'"
        cases = [
            ("efforts a number", lambda r: r["models"].update(m=5), "holds model 'm' with no record of efforts"),
            ("a bucket a list", lambda r: r["models"]["m"].update(high=[1]), f"{at} with no record of counts"),
            ("a bucket lacks a counter", lambda r: bucket(r).pop("output"), f"{at} without 'output'"),
            ("a counter as text", lambda r: bucket(r).update(input="1"),
             f"{at} with 'input' of '1', which is not a count"),
            ("a counter a boolean", lambda r: bucket(r).update(cache_read=True),
             f"{at} with 'cache_read' of True, which is not a count"),
            ("a counter a fraction", lambda r: bucket(r).update(output=2.5),
             f"{at} with 'output' of 2.5, which is not a count"),
            # A count no float can hold raised OverflowError once costed; the
            # error shortens it rather than printing 401 digits.
            ("a counter past a float", lambda r: bucket(r).update(input=10**400),
             f"{at} with 'input' of 100000000000000000...0000000000000000000, which is not a count"),
            ("a bucket's turns as text", lambda r: bucket(r).update(turns="1"),
             f"{at} with 'turns' of '1', which is not a count"),
            ("a counter at the bound", lambda r: bucket(r).update(input=10**200),
             f"{at} with 'input' of 100000000000000000...0000000000000000000, which is not a count"),
            ("a lifetime as text", lambda r: bucket(r).update(write_5m="4"),
             f"{at} with 'write_5m' of '4', which is not a count"),
            ("a long model name", long_model_lacking_output,
             f"holds model {LONG_MODEL!r} at effort 'high' without 'output'"),
            ("a tie's bucket lacks a counter", lambda r: tied_bucket(r).pop("input"),
             f"for commit abc123 {at} without 'input'"),
            ("a tie's counter as text", lambda r: tied_bucket(r).update(output="2"),
             f"for commit abc123 {at} with 'output' of '2', which is not a count"),
        ]
        for name, change, fault in cases:
            with self.subTest(name):
                with self.assertRaises(tu.ArchiveError) as raised:
                    tu.convert(3, {"2026-08-06": {"codex": damaged(change)}})
                self.assertEqual(str(raised.exception),
                                 "a damaged version 3 token archive: the codex record of 2026-08-06 " + fault)

    def test_an_old_record_with_a_count_that_is_not_one_is_refused_without_naming_an_effort(self):
        # A version 1 or 2 file has no efforts: naming the 'unrecorded' one
        # conversion made would send its reader looking for a key it lacks.
        record = dict(V2_DAY, models={"m": dict(C, input="1")})
        for version, days in ((2, {"2026-08-06": {"codex": record}}), (1, {"2026-08-06": record})):
            with self.subTest(version=version):
                with self.assertRaises(tu.ArchiveError) as raised:
                    tu.convert(version, days)
                source = "codex" if version == 2 else "claude-code"
                self.assertEqual(str(raised.exception),
                                 f"a damaged version {version} token archive: the {source} record of 2026-08-06 "
                                 "holds model 'm' with 'input' of '1', which is not a count")

    def test_the_refusal_names_the_version_and_the_versions_that_are_read(self):
        with self.assertRaisesRegex(tu.ArchiveError, "version 4 token archive; this clocwork reads versions 1 to 3"):
            tu.convert(4, {})

    def test_converting_changes_nothing_it_was_given(self):
        given = {"d": {"claude-code": copy.deepcopy(V2_DAY)}}
        before = copy.deepcopy(given)
        converted = tu.convert(2, given)
        self.assertEqual(given, before)
        converted["d"]["claude-code"]["models"]["claude-opus-4-8"]["unrecorded"]["input"] += 1
        self.assertEqual(given, before)             # and the result shares nothing with it


class TestMerge(unittest.TestCase):
    def test_new_days_are_added(self):
        merged = tu.merge({"2026-08-06": {"claude-code": entry(10)}}, {"2026-08-07": {"claude-code": entry(20)}})
        self.assertEqual(sorted(merged), ["2026-08-06", "2026-08-07"])

    def test_a_larger_scan_replaces_the_archived_record(self):
        merged = tu.merge({"2026-08-06": {"claude-code": entry(10)}}, {"2026-08-06": {"claude-code": entry(50)}})
        self.assertEqual(tu.day_total(merged["2026-08-06"]), 50)

    def test_a_smaller_scan_never_shrinks_the_archive(self):
        # Logs expire, so a rescan of an old day reports less than was archived.
        merged = tu.merge({"2026-08-06": {"claude-code": entry(50)}}, {"2026-08-06": {"claude-code": entry(10)}})
        self.assertEqual(tu.day_total(merged["2026-08-06"]), 50)

    def test_days_absent_from_the_scan_survive(self):
        merged = tu.merge({"2026-07-01": {"claude-code": entry(99)}}, {"2026-08-06": {"claude-code": entry(1)}})
        self.assertEqual(tu.day_total(merged["2026-07-01"]), 99)

    def test_each_source_keeps_its_own_larger_record(self):
        # On one day Claude Code's logs have partly expired while Codex's have
        # grown. Comparing whole days (60 archived against 50 scanned) would
        # keep the stale Codex record and lose 20 tokens for good.
        archived = {"2026-08-06": {"claude-code": entry(50), "codex": entry(10)}}
        scanned = {"2026-08-06": {"claude-code": entry(20), "codex": entry(30)}}
        merged = tu.merge(archived, scanned)["2026-08-06"]
        self.assertEqual((tu.source_total(merged["claude-code"]), tu.source_total(merged["codex"])), (50, 30))

    def test_a_source_absent_from_the_scan_keeps_its_record(self):
        merged = tu.merge({"2026-08-06": {"claude-code": entry(5), "codex": entry(7)}},
                          {"2026-08-06": {"claude-code": entry(9)}})
        self.assertEqual(tu.source_total(merged["2026-08-06"]["codex"]), 7)

    def test_the_archive_passed_in_is_not_modified(self):
        archived = {"2026-08-06": {"claude-code": entry(5)}}
        tu.merge(archived, {"2026-08-06": {"codex": entry(7)}})
        self.assertEqual(archived, {"2026-08-06": {"claude-code": entry(5)}})

    def test_an_equal_scan_replaces_the_archived_record(self):
        old = tu.convert(2, {"d": {"claude-code": V2_DAY}})
        new = {"d": {"claude-code": {"turns": 7, "models": {"claude-opus-4-8": {"high": {"input": 36, "output": 0, "cache_read": 0, "cache_write": 0}}}}}}
        self.assertEqual(tu.merge(old, new)["d"]["claude-code"], new["d"]["claude-code"])

    def test_the_winning_record_brings_its_commits(self):
        days = {}
        tu.record(days, "d", "m", C, effort="high")
        tu.record_commit(days, "d", "a" * 40, 1, "m", C, effort="high")
        kept = {"d": {"claude-code": days["d"]}}
        smaller = {"d": {"claude-code": entry(1)}}
        self.assertIn("commits", tu.merge(kept, smaller)["d"]["claude-code"])
        self.assertNotIn("commits", tu.merge(smaller, {"d": {"claude-code": entry(10)}})["d"]["claude-code"])

    def merged_record(self, archived, scanned):
        return tu.merge({"d": {"claude-code": archived}}, {"d": {"claude-code": scanned}})["d"]["claude-code"]

    def test_an_equal_scan_with_no_ties_leaves_the_archived_ties_whole(self):
        # git could not answer this run, or the branch's commits have left every
        # ref: the scan sees the same turns and no ties, and the archive is the
        # only home of the ties it has.
        archived = tied(10, ("a" * 40, 10))
        winner = self.merged_record(archived, tied(10))
        self.assertEqual(winner, archived)
        self.assertEqual(list(winner["commits"]), ["a" * 40])

    def test_an_equal_scan_that_re_keyed_the_ties_replaces_the_archived_record(self):
        # A rebase gave the same commits new hashes: the same tied tokens, so the scan's keys are the live ones.
        winner = self.merged_record(tied(10, ("a" * 40, 10)), tied(10, ("b" * 40, 10)))
        self.assertEqual(list(winner["commits"]), ["b" * 40])

    def test_an_equal_scan_that_ties_more_replaces_the_archived_record(self):
        winner = self.merged_record(tied(10, ("a" * 40, 4)), tied(10, ("b" * 40, 7)))
        self.assertEqual(list(winner["commits"]), ["b" * 40])

    def test_an_equal_scan_that_ties_less_leaves_the_archived_record(self):
        archived = tied(10, ("a" * 40, 7))
        self.assertEqual(self.merged_record(archived, tied(10, ("b" * 40, 4))), archived)

    def test_ties_are_summed_over_every_commit_before_they_are_compared(self):
        winner = self.merged_record(tied(10, ("a" * 40, 7)), tied(10, ("b" * 40, 4), ("c" * 40, 4)))
        self.assertEqual(sorted(winner["commits"]), ["b" * 40, "c" * 40])

    def test_a_larger_scan_replaces_the_record_whatever_it_ties(self):
        # Tokens are never lost for the sake of ties: the larger total comes first.
        winner = self.merged_record(tied(10, ("a" * 40, 10)), tied(11))
        self.assertEqual(tu.source_total(winner), 11)
        self.assertNotIn("commits", winner)

    def test_a_source_the_archive_lacks_is_added_with_its_ties(self):
        merged = tu.merge({}, {"d": {"claude-code": tied(10, ("a" * 40, 10))}})
        self.assertEqual(list(merged["d"]["claude-code"]["commits"]), ["a" * 40])


class TestArchiveRoundTrip(unittest.TestCase):
    def test_load_of_a_missing_file_is_empty(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(tu.load(os.path.join(d, "nope.json")), {})

    def test_save_leaves_a_readable_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "a.json")
            tu.save(p, {})
            self.assertEqual(os.stat(p).st_mode & 0o777, 0o644)

    def test_save_then_load_preserves_days(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "token_usage.json")
            days = {"2026-08-06": {"claude-code": {"turns": 2, "models": {"claude-opus-5": {"high": {
                "turns": 2, "input": 1, "output": 2, "cache_read": 3, "cache_write": 4}}}}}}
            tu.save(path, days)
            self.assertEqual(tu.load(path), days)
            with open(path) as f:
                self.assertEqual(json.load(f)["version"], 3)

    def test_archive_merges_a_scan_into_an_existing_file(self):
        with tempfile.TemporaryDirectory() as d:
            projects = os.path.join(d, "projects")
            repo = os.path.join(d, "Repo")
            write_transcripts(os.path.join(projects, paths.claude_project_dir(repo)),
                              {"a.jsonl": [turn("m1", "2026-08-06", output=7)]})
            path = os.path.join(d, "token_usage.json")
            tu.save(path, {"2026-07-01": {"claude-code": entry(5)}})
            days = tu.archive(repo, path, src.SOURCES, homes=claude_only(projects), report=ui.Reporter())
            self.assertEqual(sorted(days), ["2026-07-01", "2026-08-06"])
            self.assertEqual(tu.load(path), days)

    def test_the_archive_ties_a_commit_and_keeps_nothing_but_its_hash_and_time(self):
        # Counts, models, efforts, hashes and author times only: no subject,
        # path, session id or tool-call id reaches the file.
        with tempfile.TemporaryDirectory() as d:
            projects = os.path.join(d, "projects")
            repo = make_repo(os.path.join(d, "MyApp"))
            directory = os.path.join(projects, paths.claude_project_dir(repo))
            h = quiet_commit_session(repo, directory)
            path = os.path.join(d, "token_usage.json")
            tu.archive(repo, path, [src.by_key("claude-code")], homes=claude_only(projects), report=ui.Reporter())
            with open(path) as f:
                written = f.read()
        self.assertIn(h, json.loads(written)["days"][TIE_DAY]["claude-code"]["commits"])
        for private in ("Add parser", directory, projects, repo, "s1", "toolu_c1", "msg_t1"):
            with self.subTest(private=private):
                self.assertNotIn(private, written)

    def test_archive_without_transcripts_leaves_the_file_untouched(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "token_usage.json")
            existing = {"2026-07-01": {"claude-code": entry(5)}}
            tu.save(path, existing)
            before = os.stat(path).st_mtime_ns
            days = tu.archive(os.path.join(d, "Absent"), path, src.SOURCES,
                              homes=claude_only(os.path.join(d, "projects")), report=ui.Reporter())
            self.assertEqual(days, existing)
            self.assertEqual(os.stat(path).st_mtime_ns, before)

    def test_a_source_is_given_its_home_override_and_named_when_it_finds_nothing(self):
        seen, rec = [], Recorder()
        absent = types.SimpleNamespace(KEY="absent", LABEL="Absent Agent",
                                       default_homes=lambda env: ["/default"],
                                       scan=lambda repo, homes: seen.append(homes))
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "token_usage.json")
            tu.archive("/repo", path, [absent], homes={"absent": ["/override"]}, report=rec)
            self.assertFalse(os.path.exists(path))
        self.assertEqual(seen, [["/override"]])
        self.assertTrue(any("Absent Agent (/override)" in value for label, value in rec.of("detail")), rec.events)

    def test_an_empty_home_override_reads_nothing_rather_than_the_defaults(self):
        seen = []
        source = types.SimpleNamespace(KEY="x", LABEL="X", default_homes=lambda env: ["/default"],
                                       scan=lambda repo, homes: seen.append(homes))
        with tempfile.TemporaryDirectory() as d:
            tu.archive("/repo", os.path.join(d, "t.json"), [source], homes={"x": []}, report=ui.Reporter())
        self.assertEqual(seen, [[]])

    def test_the_phase_result_names_each_source_and_the_archive_line_keeps_its_wording(self):
        found = types.SimpleNamespace(KEY="z", LABEL="Zed", default_homes=lambda env: [],
                                      scan=lambda repo, homes: tu.ScanResult(
                                          {"2026-01-01": {"turns": 1, "models": {"m": {"unrecorded": {
                                              "turns": 1, "input": 7, "output": 3, "cache_read": 0, "cache_write": 0}}}}}, 0))
        rec = Recorder()
        with tempfile.TemporaryDirectory() as d:
            tu.archive("/repo", os.path.join(d, "t.json"), [found], report=rec)
        # The daily token job greps this line and commits it: its wording is an interface.
        self.assertEqual(rec.of("done"), [("Zed 1 day", ("Archive now 1 days, 10 tokens (+1 days, +10 tokens)",))])
        self.assertIn(("scanned", "1 day of Zed logs"), rec.of("detail"))

    def test_nothing_found_is_said_in_one_line(self):
        absent = types.SimpleNamespace(KEY="a", LABEL="Absent", default_homes=lambda env: ["/x"],
                                       scan=lambda repo, homes: None)
        rec = Recorder()
        with tempfile.TemporaryDirectory() as d:
            tu.archive("/repo", os.path.join(d, "t.json"), [absent], report=rec)
        self.assertEqual(rec.of("done"), [("no agent logs for this repository", ())])
        self.assertIn(("no logs", "Absent (/x)"), rec.of("detail"))
        self.assertIn(("archive", "unchanged: 0 days, 0 tokens"), rec.of("detail"))

    def test_a_source_that_finds_no_usage_leaves_the_archive_unwritten(self):
        empty = types.SimpleNamespace(KEY="empty", LABEL="Empty", default_homes=lambda env: [],
                                      scan=lambda repo, homes: tu.ScanResult({}, 0))
        rec = Recorder()
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "token_usage.json")
            self.assertEqual(tu.archive("/repo", path, [empty], report=rec), {})
            self.assertFalse(os.path.exists(path))
        self.assertIn(("scanned", "0 days of Empty logs"), rec.of("detail"))

    def test_unreadable_files_are_counted_with_the_sources_reason(self):
        source = types.SimpleNamespace(KEY="z", LABEL="Zed", SKIPPED="compressed files need a newer Python",
                                       default_homes=lambda env: [],
                                       scan=lambda repo, homes: tu.ScanResult({}, 0, 3))
        rec = Recorder()
        with tempfile.TemporaryDirectory() as d:
            tu.archive("/repo", os.path.join(d, "t.json"), [source], report=rec)
            self.assertFalse(os.path.exists(os.path.join(d, "t.json")))
        self.assertIn("could not read 3 Zed files: compressed files need a newer Python", rec.of("warn"))

    def test_a_source_without_a_reason_still_has_its_unreadable_files_counted(self):
        source = types.SimpleNamespace(KEY="z", LABEL="Zed", default_homes=lambda env: [],
                                       scan=lambda repo, homes: tu.ScanResult({}, 0, 2))
        rec = Recorder()
        with tempfile.TemporaryDirectory() as d:
            tu.archive("/repo", os.path.join(d, "t.json"), [source], report=rec)
        self.assertIn("could not read 2 Zed files", rec.of("warn"))

    def test_sessions_a_source_held_back_are_counted_with_its_reason(self):
        source = types.SimpleNamespace(KEY="z", LABEL="Zed", HELD="their rows are missing",
                                       default_homes=lambda env: [],
                                       scan=lambda repo, homes: tu.ScanResult({}, 0, 0, 2))
        rec = Recorder()
        with tempfile.TemporaryDirectory() as d:
            tu.archive("/repo", os.path.join(d, "t.json"), [source], report=rec)
        self.assertIn("held back 2 Zed sessions: their rows are missing", rec.of("warn"))

    def test_one_held_session_is_singular(self):
        source = types.SimpleNamespace(KEY="z", LABEL="Zed", default_homes=lambda env: [],
                                       scan=lambda repo, homes: tu.ScanResult({}, 0, 0, 1))
        rec = Recorder()
        with tempfile.TemporaryDirectory() as d:
            tu.archive("/repo", os.path.join(d, "t.json"), [source], report=rec)
        self.assertIn("held back 1 Zed session", rec.of("warn"))

    def test_a_result_that_names_no_held_sessions_reports_none(self):
        self.assertEqual(tu.ScanResult({}, 0).held, 0)

    def write_raw(self, path, data):
        with open(path, "w") as f:
            json.dump(data, f)

    def test_a_version_1_archive_is_read_as_claude_codes(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "token_usage.json")
            self.write_raw(path, {"version": 1, "days": {"2026-08-06": V2_DAY}})
            days = tu.load(path)
            self.assertEqual(list(days["2026-08-06"]), ["claude-code"])
            self.assertEqual(days["2026-08-06"]["claude-code"]["turns"], 7)
            self.assertEqual(tu.model_counts(days["2026-08-06"]["claude-code"]), V2_DAY["models"])

    def test_upgrading_a_version_1_archive_keeps_every_day_total(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "token_usage.json")
            v1 = {"2026-08-06": old_day(5), "2026-08-07": old_day(11, model="claude-fable-5-1")}
            self.write_raw(path, {"version": 1, "days": v1})
            tu.save(path, tu.load(path))
            with open(path) as f:
                self.assertEqual(json.load(f)["version"], 3)
            self.assertEqual({date: tu.day_total(day) for date, day in tu.load(path).items()},
                             {"2026-08-06": 5, "2026-08-07": 11})
            with open(os.path.join(d, "token_usage.v1.json")) as f:
                self.assertEqual(json.load(f), {"version": 1, "days": v1})

    def test_archiving_over_a_version_2_file_converts_it_and_loses_no_count(self):
        # One turn() is input 1, output 10, cache read 1,000 and cache write 100: 1,111 tokens.
        turn_counts = {"input": 1, "output": 10, "cache_read": 1000, "cache_write": 100}
        v2 = {"version": 2, "days": {
            "2026-08-01": {"claude-code": old_day(500)},                                   # absent from the scan
            "2026-08-02": {"claude-code": old_day(50000)},                                 # the scan finds less
            "2026-08-03": {"claude-code": {"turns": 1, "models": {"claude-opus-5": turn_counts}}},  # the same
        }}
        with tempfile.TemporaryDirectory() as d:
            projects = os.path.join(d, "projects")
            repo = os.path.join(d, "MyApp")
            write_transcripts(os.path.join(projects, paths.claude_project_dir(repo)), {"a.jsonl": [
                turn("m2", "2026-08-02", effort="high"),
                turn("m3", "2026-08-03", effort="high"),
                turn("m4", "2026-08-04", effort="high"),                                   # only in the scan
            ]})
            path = os.path.join(d, "token_usage.json")
            kept = os.path.join(d, "token_usage.v2.json")
            self.write_raw(path, v2)
            with open(path, "rb") as f:
                original = f.read()

            tu.archive(repo, path, src.SOURCES, homes=claude_only(projects), report=ui.Reporter())
            with open(path) as f:
                self.assertEqual(json.load(f)["version"], 3)
            with open(kept, "rb") as f:
                self.assertEqual(f.read(), original)
            days = tu.load(path)
            self.assertEqual(sorted(days), ["2026-08-01", "2026-08-02", "2026-08-03", "2026-08-04"])
            for date, sources in v2["days"].items():
                for source, record in sources.items():
                    counts = tu.model_counts(days[date][source])
                    for model, old in record["models"].items():
                        for k in tu.COUNTERS:
                            with self.subTest(date=date, model=model, counter=k):
                                self.assertGreaterEqual(counts[model][k], old[k])

            def efforts(date):
                return {effort for _, effort, _ in tu.buckets(days[date]["claude-code"])}
            self.assertEqual(tu.model_counts(days["2026-08-01"]["claude-code"]), old_day(500)["models"])
            self.assertEqual(efforts("2026-08-01"), {"unrecorded"})
            self.assertEqual(tu.model_counts(days["2026-08-02"]["claude-code"]), old_day(50000)["models"])
            self.assertEqual(efforts("2026-08-02"), {"unrecorded"})       # the archived record, whole
            self.assertEqual(efforts("2026-08-03"), {"high"})             # the scan's, on an equal total
            self.assertEqual(tu.source_total(days["2026-08-03"]["claude-code"]), 1111)
            self.assertEqual(efforts("2026-08-04"), {"high"})

            with open(path, "rb") as f:
                converted = f.read()
            tu.archive(repo, path, src.SOURCES, homes=claude_only(projects), report=ui.Reporter())
            with open(path, "rb") as f:
                self.assertEqual(f.read(), converted)
            with open(kept, "rb") as f:
                self.assertEqual(f.read(), original)
            self.assertEqual(sorted(os.listdir(d)), ["projects", "token_usage.json", "token_usage.v2.json"])

    def test_an_unknown_version_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "token_usage.json")
            for data in ({"version": 99, "days": {}}, {"days": {}},
                         {"version": 2.0, "days": {}}, {"version": True, "days": {}}):
                with self.subTest(data=data):
                    self.write_raw(path, data)
                    with self.assertRaises(tu.ArchiveError) as raised:
                        tu.load(path)
                    self.assertIn(path, str(raised.exception))
                    self.assertIn(f"version {data.get('version')} token archive; this clocwork reads versions 1 to 3",
                                  str(raised.exception))
                    with open(path, "rb") as f:
                        before = f.read()
                    with self.assertRaises(tu.ArchiveError):
                        tu.save(path, {"2026-08-07": {"claude-code": entry(1)}})
                    with open(path, "rb") as f:
                        self.assertEqual(f.read(), before)
                    self.assertEqual(os.listdir(d), ["token_usage.json"])

    def test_a_damaged_older_archive_is_refused_by_path_and_never_replaced(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "token_usage.json")
            record = copy.deepcopy(V2_DAY)
            del record["models"]["claude-opus-4-8"]["output"]
            self.write_raw(path, {"version": 2, "days": {"2026-08-06": {"claude-code": record}}})
            with open(path, "rb") as f:
                before = f.read()
            for attempt in (lambda: tu.load(path), lambda: tu.save(path, {"2026-08-07": {"claude-code": entry(1)}})):
                with self.assertRaises(tu.ArchiveError) as raised:
                    attempt()
                self.assertTrue(str(raised.exception).startswith(path + " is "), str(raised.exception))
                self.assertIn("2026-08-06", str(raised.exception))
            with open(path, "rb") as f:
                self.assertEqual(f.read(), before)
            self.assertEqual(os.listdir(d), ["token_usage.json"])

    def test_whatever_the_writers_save_loads_back(self):
        # Were load to refuse what save wrote, every later run would stop on
        # the file it made. count() keeps a value below 2**64, such as a
        # log's sentinel 2**64 - 1, and two scans of it summed by add_days
        # (Copilot's two stores) pass 2**64; a value past it is no count.
        sentinel = {}
        tu.record(sentinel, "2026-08-06", "m", tu.additive(2**64 - 1, 1, 1, 1))
        summed = {}
        tu.add_days(summed, sentinel)
        tu.add_days(summed, sentinel)
        past = {}
        tu.record(past, "2026-08-06", "m", tu.additive(10**400, 1, 1, 1))
        for name, days in (("a sentinel", sentinel), ("two summed", summed), ("past a count", past)):
            with self.subTest(name), tempfile.TemporaryDirectory() as d:
                path = os.path.join(d, "token_usage.json")
                archived = {"2026-08-06": {"copilot": days["2026-08-06"]}}
                tu.save(path, archived)
                self.assertEqual(tu.load(path), archived)
        self.assertEqual(tu.model_counts(summed["2026-08-06"])["m"]["input"], 2 * (2**64 - 1))
        self.assertEqual(tu.model_counts(past["2026-08-06"])["m"]["input"], 0)

    def test_an_archive_at_the_bound_is_costed_without_overflow(self):
        # The largest count load takes, in every counter of a priced model
        # on a thousand days: no total or cost reckoned from it passes what a
        # float holds. Counts near 10**308, which load once took, cost inf;
        # the bucket table's "a counter at the bound" case refuses those.
        top = 10**200 - 1
        bucket = {"turns": 1, "input": top, "output": top, "cache_read": top, "cache_write": top}
        first = datetime(2026, 1, 1)
        days = {(first + timedelta(days=i)).strftime("%Y-%m-%d"):
                {"claude-code": {"turns": 1, "models": {"claude-opus-4-8": {"high": dict(bucket)}}}}
                for i in range(1000)}
        self.assertIs(tu.convert(3, days), days)
        usd = an.cost_estimate({date: day["claude-code"] for date, day in days.items()})["measured_usd"]
        self.assertTrue(math.isfinite(usd), usd)
        self.assertGreater(usd, 10**190)

    def test_an_archive_nested_too_deep_to_write_is_refused_and_kept(self):
        # A key no reader looks at, nested deeper than save can lay out,
        # though not deeper than load can read: archive() merges the loaded
        # record into what it saves, and laying it out raised RecursionError.
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "token_usage.json")
            deep = '{"a": ' * 5000 + "1" + "}" * 5000
            with open(path, "w") as f:
                f.write('{"version": 3, "days": {"2026-08-06": {"claude-code": {"turns": 1, "models": {}, "x": '
                        + deep + "}}}}")
            with open(path, "rb") as f:
                before = f.read()
            merged = tu.merge(tu.load(path), {"2026-08-07": {"claude-code": entry(1)}})
            with self.assertRaises(tu.ArchiveError) as raised:
                tu.save(path, merged)
            self.assertEqual(str(raised.exception),
                             f"refusing to save {path}: a value in it is nested too deep to write")
            with open(path, "rb") as f:
                self.assertEqual(f.read(), before)
            self.assertEqual(os.listdir(d), ["token_usage.json"])

    def test_a_refusal_to_save_names_a_strange_date_on_one_line(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "token_usage.json")
            tu.save(path, {"2026-08-06\nX": {"claude-code": entry(5)}})
            with self.assertRaises(tu.ArchiveError) as raised:
                tu.save(path, {})
            self.assertEqual(str(raised.exception), f"refusing to save {path}: claude-code on "
                             "'2026-08-06\\nX' would fall from 5 to 0 tokens")

    def test_each_damaged_shape_is_refused_by_path_and_never_replaced(self):
        for name, before in DAMAGED_ARCHIVES:
            with self.subTest(name), tempfile.TemporaryDirectory() as d:
                path = os.path.join(d, "token_usage.json")
                with open(path, "wb") as f:
                    f.write(before)
                for attempt in (lambda: tu.load(path),
                                lambda: tu.save(path, {"2026-08-07": {"claude-code": entry(1)}})):
                    with self.assertRaises(tu.ArchiveError) as raised:
                        attempt()
                    message = str(raised.exception)
                    self.assertTrue(message.startswith(path + " is "), message)
                    self.assertNotIn("\n", message)
                    self.assertLess(len(message), len(path) + 300, message[:400])
                with open(path, "rb") as f:
                    self.assertEqual(f.read(), before)
                self.assertEqual(os.listdir(d), ["token_usage.json"])

    def test_the_first_save_over_an_older_archive_keeps_it_once(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "token_usage.json")
            self.write_raw(path, {"version": 2, "days": {"2026-08-06": {"claude-code": V2_DAY}}})
            with open(path, "rb") as f:
                original = f.read()
            tu.save(path, tu.load(path))
            kept = os.path.join(d, "token_usage.v2.json")
            with open(kept, "rb") as f:
                self.assertEqual(f.read(), original)
            self.assertEqual(os.stat(kept).st_mode & 0o777, 0o644)
            with open(path) as f:
                self.assertEqual(json.load(f)["version"], 3)
            with open(kept, "w") as f:
                f.write("mine")
            tu.save(path, tu.load(path))                 # version 3 over version 3: no copy
            self.write_raw(path, {"version": 2, "days": {"2026-08-06": {"claude-code": V2_DAY}}})
            tu.save(path, tu.load(path))                 # a kept copy is never overwritten
            with open(kept) as f:
                self.assertEqual(f.read(), "mine")
            self.assertEqual(sorted(os.listdir(d)), ["token_usage.json", "token_usage.v2.json"])

    def test_a_copy_that_fails_while_it_is_written_leaves_no_copy_and_no_temporary_file(self):
        # The kept name must not exist until the copy is whole: a process
        # killed mid-write would otherwise leave a truncated copy that no
        # later save replaces.
        real = tempfile.NamedTemporaryFile
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "token_usage.json")
            kept = os.path.join(d, "token_usage.v2.json")
            self.write_raw(path, {"version": 2, "days": {"2026-08-06": {"claude-code": V2_DAY}}})
            with open(path, "rb") as f:
                before = f.read()
            seen = []

            def failing(*args, **kwargs):
                made = real(*args, **kwargs)
                if "b" in kwargs.get("mode", args[0] if args else "w+b"):
                    def write(data):
                        made.file.write(data[:10])
                        made.file.flush()
                        seen.append(os.path.exists(kept))
                        raise OSError("disk full")
                    made.write = write
                return made
            with mock.patch.object(tu.tempfile, "NamedTemporaryFile", side_effect=failing):
                with self.assertRaisesRegex(OSError, "disk full"):
                    tu.save(path, tu.load(path))
            self.assertEqual(seen, [False])
            with open(path, "rb") as f:
                self.assertEqual(f.read(), before)
            self.assertEqual(os.listdir(d), ["token_usage.json"])

    def test_where_hard_links_are_not_supported_the_copy_is_written_in_place(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "token_usage.json")
            kept = os.path.join(d, "token_usage.v2.json")
            old = {"version": 2, "days": {"2026-08-06": {"claude-code": V2_DAY}}}
            self.write_raw(path, old)
            with open(path, "rb") as f:
                original = f.read()
            with mock.patch.object(tu.os, "link", side_effect=OSError(errno.EPERM, "not supported")) as link:
                tu.save(path, tu.load(path))
                link.assert_called_once()
                with open(kept, "rb") as f:
                    self.assertEqual(f.read(), original)
                self.assertEqual(os.stat(kept).st_mode & 0o777, 0o644)
                self.assertEqual(sorted(os.listdir(d)), ["token_usage.json", "token_usage.v2.json"])
                with open(kept, "w") as f:
                    f.write("mine")
                self.write_raw(path, old)
                tu.save(path, tu.load(path))             # still never overwritten
            with open(kept) as f:
                self.assertEqual(f.read(), "mine")
            self.assertEqual(sorted(os.listdir(d)), ["token_usage.json", "token_usage.v2.json"])

    def test_the_kept_copy_is_named_beside_the_archive_by_the_version_it_holds(self):
        self.assertEqual(tu.kept_copy("/w/token_usage.json", 2), "/w/token_usage.v2.json")
        self.assertEqual(tu.kept_copy("/w/token_usage.json", 1), "/w/token_usage.v1.json")

    def test_loading_an_older_archive_does_not_rewrite_it(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "token_usage.json")
            self.write_raw(path, {"version": 2, "days": {"2026-08-06": {"claude-code": V2_DAY}}})
            with open(path, "rb") as f:
                before = f.read()
            self.assertEqual(tu.day_total(tu.load(path)["2026-08-06"]), 36)
            with open(path, "rb") as f:
                self.assertEqual(f.read(), before)
            self.assertEqual(os.listdir(d), ["token_usage.json"])

    def test_a_save_that_would_lower_a_days_total_is_refused_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "token_usage.json")
            tu.save(path, {"2026-08-06": {"claude-code": entry(9), "codex": entry(4)}})
            with open(path, "rb") as f:
                before = f.read()
            for smaller in ({"2026-08-06": {"claude-code": entry(8), "codex": entry(4)}},   # one source lower
                            {"2026-08-06": {"claude-code": entry(8), "codex": entry(40)}},  # ... though the day is higher
                            {"2026-08-06": {"claude-code": entry(9)}},                        # a source gone
                            {}):                                                              # a day gone
                with self.subTest(smaller=smaller), self.assertRaises(tu.ArchiveError):
                    tu.save(path, smaller)
            with open(path, "rb") as f:
                self.assertEqual(f.read(), before)
            self.assertEqual(os.listdir(d), ["token_usage.json"])

    def test_the_refusal_names_the_source_and_day_and_both_totals(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "token_usage.json")
            tu.save(path, {"2026-08-05": {"claude-code": entry(1234)}, "2026-08-06": {"codex": entry(4000)}})
            with self.assertRaises(tu.ArchiveError) as raised:
                tu.save(path, {"2026-08-05": {"claude-code": entry(1234)}, "2026-08-06": {"codex": entry(3999)}})
            message = str(raised.exception)
            for part in ("codex", "2026-08-06", "4,000", "3,999"):
                self.assertIn(part, message)
            self.assertNotIn("2026-08-05", message)

    def test_a_refusal_over_an_older_archive_keeps_no_copy_of_it(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "token_usage.json")
            self.write_raw(path, {"version": 2, "days": {"2026-08-06": {"claude-code": V2_DAY}}})     # 36 tokens
            with open(path, "rb") as f:
                before = f.read()
            with self.assertRaises(tu.ArchiveError):
                tu.save(path, {"2026-08-06": {"claude-code": entry(35)}})
            with open(path, "rb") as f:
                self.assertEqual(f.read(), before)
            self.assertEqual(os.listdir(d), ["token_usage.json"])

    def test_an_older_archive_saved_at_the_same_totals_is_accepted(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "token_usage.json")
            self.write_raw(path, {"version": 2, "days": {"2026-08-06": {"claude-code": V2_DAY}}})
            tu.save(path, {"2026-08-06": {"claude-code": entry(36)}})
            self.assertEqual(tu.day_total(tu.load(path)["2026-08-06"]), 36)

    def test_a_failed_write_leaves_an_older_archive_and_the_directory_as_they_were(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "token_usage.json")
            self.write_raw(path, {"version": 2, "days": {"2026-08-06": {"claude-code": old_day(1)}}})
            with open(path, "rb") as f:
                before = f.read()
            with self.assertRaises(TypeError):
                tu.save(path, {"2026-08-06": {"claude-code": unwritable(5)}})
            with open(path, "rb") as f:
                self.assertEqual(f.read(), before)
            self.assertEqual(os.listdir(d), ["token_usage.json"])

    def test_a_replace_that_fails_leaves_no_temporary_file_and_no_kept_copy(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "token_usage.json")
            self.write_raw(path, {"version": 2, "days": {"2026-08-06": {"claude-code": V2_DAY}}})
            with open(path, "rb") as f:
                before = f.read()
            with mock.patch.object(tu.os, "replace", side_effect=OSError("disk gone")):
                with self.assertRaises(OSError):
                    tu.save(path, tu.load(path))
            with open(path, "rb") as f:
                self.assertEqual(f.read(), before)
            self.assertEqual(os.listdir(d), ["token_usage.json"])

    def test_a_corrupt_archive_is_never_replaced_by_a_save(self):
        # load() raises on one so that no scan is merged into nothing; save()
        # reads the file it replaces for the same reason.
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "token_usage.json")
            for text in ('{"version": 3, "days": {"2026-08-06": {"claude-c', ""):
                with self.subTest(text=text):
                    with open(path, "w") as f:
                        f.write(text)
                    # ArchiveError, which the command reports on one line.
                    with self.assertRaises(tu.ArchiveError):
                        tu.save(path, {"2026-08-07": {"claude-code": entry(1)}})
                    with open(path) as f:
                        self.assertEqual(f.read(), text)
                    self.assertEqual(os.listdir(d), ["token_usage.json"])

    def test_an_archive_of_another_version_is_never_replaced_by_a_save(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "token_usage.json")
            self.write_raw(path, {"version": 99, "days": {"2026-08-06": {"claude-code": entry(5)}}})
            with open(path, "rb") as f:
                before = f.read()
            with self.assertRaises(tu.ArchiveError):
                tu.save(path, {"2026-08-07": {"claude-code": entry(1)}})
            with open(path, "rb") as f:
                self.assertEqual(f.read(), before)
            self.assertEqual(os.listdir(d), ["token_usage.json"])

    def test_a_larger_record_with_another_model_mix_is_written(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "token_usage.json")
            tu.save(path, {"d": {"claude-code": entry(9, model="claude-opus-5")}})
            tu.save(path, {"d": {"claude-code": entry(10, model="claude-sonnet-5-5")}})
            self.assertEqual(list(tu.load(path)["d"]["claude-code"]["models"]), ["claude-sonnet-5-5"])
            self.assertEqual(os.listdir(d), ["token_usage.json"])        # a version 3 archive is kept no copy of

    def test_a_save_that_only_adds_days_and_sources_is_accepted(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "token_usage.json")
            tu.save(path, {"2026-08-06": {"claude-code": entry(9)}, "2026-08-07": {"claude-code": entry(3)}})
            tu.save(path, {"2026-08-06": {"claude-code": entry(9)}, "2026-08-07": {"claude-code": entry(3)},
                           "2026-08-08": {"codex": entry(1)}})
            self.assertEqual(sorted(tu.load(path)), ["2026-08-06", "2026-08-07", "2026-08-08"])

    def test_the_layout_is_json_with_one_space_of_indent_and_days_in_order(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "token_usage.json")
            days = {"2026-08-07": {"codex": entry(3)}, "2026-08-06": {"claude-code": entry(9), "codex": {"turns": 0, "models": {}}}}
            tu.save(path, days)
            with open(path) as f:
                self.assertEqual(f.read(), json.dumps({"version": 3, "days": dict(sorted(days.items()))}, indent=1) + "\n")

    def test_commits_round_trip_on_one_line_each(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "token_usage.json")
            days = {}
            tu.record(days, "d", "m", C, effort="high")
            tu.record_commit(days, "d", "a" * 40, 1795176000, "m", C, effort="high")
            tu.record_commit(days, "d", "b" * 40, 1795176060, "m", C, effort="high")
            tu.save(path, {"d": {"claude-code": days["d"]}})
            self.assertEqual(tu.load(path), {"d": {"claude-code": days["d"]}})
            with open(path) as f:
                lines = f.read().splitlines()
            self.assertEqual(sum("a" * 40 in line for line in lines), 1)
            self.assertEqual(sum('"at"' in line for line in lines), 2)
            tied = next(line for line in lines if "a" * 40 in line)
            self.assertEqual(tied.strip().rstrip(","),
                             json.dumps("a" * 40) + ": " + json.dumps(days["d"]["commits"]["a" * 40], separators=(",", ":")))

    def test_archive_files_each_scan_under_its_source(self):
        found = types.SimpleNamespace(KEY="found", LABEL="Found", default_homes=lambda env: [],
                                      scan=lambda repo, homes: tu.ScanResult({"2026-08-06": entry(4)}, 0))
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "token_usage.json")
            tu.save(path, {"2026-08-06": {"claude-code": entry(9)}})
            days = tu.archive("/repo", path, [found], report=ui.Reporter())
            self.assertEqual(days, {"2026-08-06": {"claude-code": entry(9), "found": entry(4)}})

    def test_a_failed_save_leaves_the_previous_archive_intact(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "token_usage.json")
            original = {"2026-08-06": {"claude-code": entry(2)}}
            tu.save(path, original)
            # Attempt to save with an unserialisable value (will fail during json.dump)
            bad_data = {"2026-08-06": {"claude-code": unwritable(5)}}
            with self.assertRaises(TypeError):
                tu.save(path, bad_data)
            # Verify the original file is still intact, with nothing left beside it
            self.assertEqual(tu.load(path), original)
            self.assertEqual(os.listdir(d), ["token_usage.json"])


class TestCommits(unittest.TestCase):
    def test_a_commit_collects_the_usage_tied_to_it_by_model_and_effort(self):
        days = {}
        tu.record(days, "d", "m", C, effort="high")
        tu.record_commit(days, "d", "a" * 40, 1795176000, "m", C, effort="high")
        tu.record_commit(days, "d", "a" * 40, 1795176000, "m", dict(C, write_5m=2), effort="high")
        tu.record_commit(days, "d", "a" * 40, 1795176000, "n", C)
        commit = days["d"]["commits"]["a" * 40]
        self.assertEqual(commit["at"], 1795176000)
        self.assertEqual(commit["models"]["m"], {"high": {"input": 2, "output": 4, "cache_read": 6, "cache_write": 8, "write_5m": 2}})
        self.assertEqual(commit["models"]["n"], {"unrecorded": C})

    def test_a_commit_is_one_entry_per_hash(self):
        days = {}
        tu.record(days, "d", "m", C)
        tu.record_commit(days, "d", "a" * 40, 1, "m", C)
        tu.record_commit(days, "d", "b" * 40, 2, "m", C)
        self.assertEqual({h: c["at"] for h, c in days["d"]["commits"].items()}, {"a" * 40: 1, "b" * 40: 2})

    def test_tying_usage_to_a_commit_counts_no_turn_and_no_token_again(self):
        days = {}
        tu.record(days, "d", "m", C, effort="high")
        before = (days["d"]["turns"], tu.source_total(days["d"]), tu.model_counts(days["d"]))
        tu.record_commit(days, "d", "a" * 40, 1, "m", C, effort="high")
        self.assertEqual((days["d"]["turns"], tu.source_total(days["d"]), tu.model_counts(days["d"])), before)

    def test_tied_tokens_are_the_four_counters_over_every_bucket_of_every_commit(self):
        days = {}
        tu.record(days, "d", "m", C)
        tu.record_commit(days, "d", "a" * 40, 1, "m", dict(C, write_5m=4), effort="high")
        tu.record_commit(days, "d", "a" * 40, 1, "m", C, effort="low")
        tu.record_commit(days, "d", "b" * 40, 2, "n", C)
        self.assertEqual(tu.tied_total(days["d"]), 30)          # not the lifetimes, not the record's own 10

    def test_a_record_with_no_commits_ties_nothing(self):
        self.assertEqual(tu.tied_total(entry(5)), 0)
        self.assertEqual(tu.tied_total({"turns": 0, "models": {}, "commits": {}}), 0)

    def test_a_commit_needs_the_day_its_turn_was_recorded_on(self):
        with self.assertRaises(KeyError):
            tu.record_commit({}, "d", "a" * 40, 1, "m", C)


class TestCounters(unittest.TestCase):
    """Every reader reduces its provider's fields to four disjoint counters."""

    def test_additive_takes_counters_as_reported(self):
        self.assertEqual(tu.additive(1, 2, 3, 4),
                         {"input": 1, "output": 2, "cache_read": 3, "cache_write": 4})

    def test_additive_treats_missing_values_as_zero(self):
        self.assertEqual(tu.additive(None, 5),
                         {"input": 0, "output": 5, "cache_read": 0, "cache_write": 0})

    def test_inclusive_takes_cached_and_written_tokens_out_of_the_prompt(self):
        # An OpenAI-style prompt of 1,000 tokens, 700 read from cache and 200 written to it.
        self.assertEqual(tu.inclusive(prompt=1000, output=50, cached=700, cache_write=200),
                         {"input": 100, "output": 50, "cache_read": 700, "cache_write": 200})

    def test_an_inclusive_reading_sums_to_the_prompt_plus_the_output(self):
        # Summing the four counters must not count a cached token twice.
        self.assertEqual(sum(tu.inclusive(prompt=1000, output=50, cached=700, cache_write=200).values()), 1050)

    def test_a_count_past_2_to_the_64_is_zero(self):
        # No log writes a token count that large: it is a sentinel or damage,
        # and kept, it could sum past what the archive will load.
        self.assertEqual(tu.count(2**64 - 1), 2**64 - 1)
        for value in (2**64, -(2**64), 10**400):
            with self.subTest(value=value):
                self.assertEqual(tu.count(value), 0)
        self.assertEqual(tu.additive(10**400, 5)["input"], 0)

    def test_a_count_that_is_not_an_integer_is_zero(self):
        # No agent writes these; every reader gives them the same meaning.
        self.assertEqual(tu.additive("ten", 1.5, True, [3]), tu.empty_counts())
        self.assertEqual(tu.inclusive(prompt="100", output=5, cached=2.0, cache_write=None),
                         {"input": 0, "output": 5, "cache_read": 0, "cache_write": 0})
        self.assertEqual(tu.inclusive(prompt=100, output=5, cached=False)["input"], 100)

    def test_writes_never_exceed_the_cache_write_count(self):
        self.assertEqual(tu.writes(100, 30, 70), {"write_5m": 30, "write_1h": 70})
        self.assertEqual(tu.writes(100, 30, None), {"write_5m": 30, "write_1h": 0})
        self.assertEqual(tu.writes(100, 150, 70), {"write_5m": 100, "write_1h": 0})
        self.assertEqual(tu.writes(100, 60, 70), {"write_5m": 60, "write_1h": 40})
        self.assertEqual(tu.writes(100, -5, "x"), {"write_5m": 0, "write_1h": 0})

    def test_counters_never_go_negative(self):
        self.assertEqual(tu.inclusive(prompt=10, cached=40)["input"], 0)
        self.assertEqual(tu.additive(-3)["input"], 0)

    def test_text_is_a_non_empty_string_or_nothing(self):
        self.assertEqual(tu.text("r1"), "r1")
        for value in ("", None, 5, ["r1"], {"id": "r1"}):
            with self.subTest(value=value):
                self.assertIsNone(tu.text(value))

    def test_day_is_the_date_a_timestamp_starts_with_or_nothing(self):
        self.assertEqual(tu.day("2026-09-01T10:00:00.000Z"), "2026-09-01")
        self.assertEqual(tu.day("2026-09-01"), "2026-09-01")
        for value in ("", "yesterday", "2026-09", "09/01/2026", None, 1756000000, ["2026-09-01"], {"d": 1},
                      "\uff12\uff10\uff12\uff16-\uff10\uff19-\uff10\uff11T10:00:00Z", "\u0662\u0660\u0662\u0666-09-01"):
            with self.subTest(value=value):
                self.assertEqual(tu.day(value), "")

    def test_a_timestamp_with_an_offset_lands_on_its_utc_day(self):
        # Every archived day is a UTC day; a stamp written in another zone
        # must not put its usage on that zone's date.
        self.assertEqual(tu.day("2026-08-07T00:30:00+02:00"), "2026-08-06")
        self.assertEqual(tu.day("2026-08-06T23:30:00-02:00"), "2026-08-07")
        self.assertEqual(tu.day("2026-08-06T23:30:00.250+00:00"), "2026-08-06")
        # Without a zone there is nothing to convert from.
        self.assertEqual(tu.day("2026-08-06T23:30:00"), "2026-08-06")
        # An offset that carries the stamp past the calendar's end cannot be
        # converted, and must not stop a scan: the date is taken as written.
        self.assertEqual(tu.day("9999-12-31T23:30:00-02:00"), "9999-12-31")
        self.assertEqual(tu.day("0001-01-01T00:30:00+02:00"), "0001-01-01")

    def test_split_shares_out_every_token(self):
        parts = tu.split({"input": 10, "output": 1, "cache_read": 0, "cache_write": 5, "write_5m": 2}, 3)
        self.assertEqual([p["input"] for p in parts], [4, 3, 3])
        self.assertEqual([p["output"] for p in parts], [1, 0, 0])
        self.assertEqual([p["write_5m"] for p in parts], [1, 1, 0])

    def test_split_keeps_every_key_and_sums_to_the_whole(self):
        counts = {"input": 7, "output": 100, "cache_read": 3, "cache_write": 0}
        for n in (1, 2, 5):
            with self.subTest(n=n):
                parts = tu.split(counts, n)
                self.assertEqual(len(parts), n)
                for key, value in counts.items():
                    self.assertEqual(sum(p[key] for p in parts), value)
                self.assertTrue(all(set(p) == set(counts) for p in parts))

    def test_a_turn_split_over_commits_holds_each_part_s_lifetimes_to_its_cache_writes(self):
        turn = {"input": 3, "output": 5, "cache_read": 7, "cache_write": 2, "write_5m": 1, "write_1h": 1}
        parts = tu.split_turn(turn, 2)
        for part in parts:
            self.assertLessEqual(part["write_5m"] + part["write_1h"], part["cache_write"], part)
        for k in tu.COUNTERS:
            self.assertEqual(sum(part[k] for part in parts), turn[k], k)
        # A turn whose log gives no lifetimes is split as split() splits it.
        plain = {"input": 3, "output": 5, "cache_read": 7, "cache_write": 2}
        self.assertEqual(tu.split_turn(plain, 2), tu.split(plain, 2))

    def test_epoch_reads_utc_and_offset_stamps(self):
        self.assertEqual(tu.epoch("2026-11-20T12:00:00.000Z"), 1795176000.0)
        self.assertEqual(tu.epoch("2026-11-20T13:00:00+01:00"), 1795176000.0)
        self.assertEqual(tu.epoch("2026-11-20T12:00:00"), 1795176000.0)
        for bad in (None, 5, "", "yesterday"):
            self.assertIsNone(tu.epoch(bad))

    def test_day_ms_is_empty_when_the_timestamp_is_out_of_range(self):
        # OpenCode calls day_ms on every record. A stamp datetime cannot place
        # must be no day, as zero already is, or that one record stops the scan.
        ms = 1_700_000_000_000
        placed = datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%d")
        self.assertEqual(tu.day_ms(ms), placed)
        self.assertEqual(tu.day_ms(10 ** 30), "")
        self.assertEqual(tu.day_ms(0), "")
        self.assertEqual(tu.day_ms(-5), "")

    def test_a_model_that_is_not_a_name_is_recorded_as_unknown(self):
        days = {}
        for model in (["gpt-5.5"], {"name": "gpt-5.5"}, 5, ""):
            tu.record(days, "2026-08-06", model, tu.additive(output=1))
        self.assertEqual(tu.model_counts(days["2026-08-06"]), {"unknown": tu.additive(output=4)})

    def test_record_adds_a_turn_and_its_counters(self):
        days = {}
        tu.record(days, "2026-08-06", "m", tu.additive(1, 2, 3, 4))
        tu.record(days, "2026-08-06", "m", tu.additive(1, 2, 3, 4))
        tu.record(days, "2026-08-06", None, tu.additive(output=9))
        self.assertEqual(days["2026-08-06"]["turns"], 3)
        counts = tu.model_counts(days["2026-08-06"])
        self.assertEqual(counts["m"], {"input": 2, "output": 4, "cache_read": 6, "cache_write": 8})
        self.assertEqual(counts["unknown"]["output"], 9)

    def test_record_files_a_turn_under_its_model_and_effort(self):
        days = {}
        tu.record(days, "2026-11-20", "claude-sonnet-5-5", C, effort="high")
        tu.record(days, "2026-11-20", "claude-sonnet-5-5", C, effort="xhigh")
        tu.record(days, "2026-11-20", "claude-sonnet-5-5", C, effort="high")
        models = days["2026-11-20"]["models"]
        self.assertEqual(models["claude-sonnet-5-5"]["high"],
                         {"turns": 2, "input": 2, "output": 4, "cache_read": 6, "cache_write": 8})
        self.assertEqual(models["claude-sonnet-5-5"]["xhigh"]["turns"], 1)
        self.assertEqual(days["2026-11-20"]["turns"], 3)

    def test_an_effort_that_is_not_a_word_is_unrecorded(self):
        for effort in (None, "", 3, {"level": "high"}, ["high"]):
            with self.subTest(effort=effort):
                days = {}
                tu.record(days, "2026-11-20", "m", C, effort=effort)
                self.assertEqual(list(days["2026-11-20"]["models"]["m"]), ["unrecorded"])

    def test_write_lifetimes_add_up_only_where_given(self):
        days = {}
        tu.record(days, "d", "m", dict(C, write_5m=1, write_1h=3), effort="high")
        tu.record(days, "d", "m", C, effort="high")
        b = days["d"]["models"]["m"]["high"]
        self.assertEqual((b["cache_write"], b["write_5m"], b["write_1h"]), (8, 1, 3))
        tu.record(days, "d", "m", C, effort="low")
        self.assertNotIn("write_5m", days["d"]["models"]["m"]["low"])

    def test_totals_read_the_four_counters_and_nothing_else(self):
        days = {}
        tu.record(days, "d", "m", dict(C, write_5m=4), effort="high")
        self.assertEqual(tu.source_total(days["d"]), 10)
        self.assertEqual(tu.model_counts(days["d"]), {"m": C})

    def test_a_model_is_counted_across_its_efforts(self):
        days = {}
        tu.record(days, "d", "m", C, effort="high")
        tu.record(days, "d", "m", C, effort="low")
        tu.record(days, "d", "n", C)
        self.assertEqual(tu.model_counts(days["d"]), {"m": {k: 2 * v for k, v in C.items()}, "n": C})
        self.assertEqual(tu.source_total(days["d"]), 30)

    def test_add_days_adds_buckets_turns_and_lifetimes(self):
        a, b = {}, {}
        tu.record(a, "d", "m", dict(C, write_5m=1), effort="high")
        tu.record(b, "d", "m", dict(C, write_5m=2), effort="high")
        tu.record(b, "e", "n", C, turns=5)
        tu.add_days(a, b)
        self.assertEqual(a["d"]["models"]["m"]["high"],
                         {"turns": 2, "input": 2, "output": 4, "cache_read": 6, "cache_write": 8, "write_5m": 3})
        self.assertEqual((a["d"]["turns"], a["e"]["turns"], a["e"]["models"]["n"]["unrecorded"]["turns"]), (2, 5, 5))


# Counters at the top and no models: the shape a version 2 record has, which a
# version 3 archive does not.
_BARE = {"turns": 1, "input": 1, "output": 2, "cache_read": 3, "cache_write": 4}
_BUCKET = {"unrecorded": {"input": 1, "output": 0, "cache_read": 0, "cache_write": 0}}


def _v3(record, commit=None):
    """One version 3 archive holding `record` for codex on 2026-08-06."""
    if commit is not None:
        record = {"turns": 1, "models": {"m": _BUCKET}, "commits": {"abc": commit}}
    return {"version": 3, "days": {"2026-08-06": {"codex": record}}}


class TestDamagedArchive(unittest.TestCase):
    """Shapes tokens.load used to let through, or to crash on, before the
    readers that trust a version 3 record ever saw them."""

    def refuse(self, data, *needles):
        with tempfile.TemporaryDirectory() as d:
            repo = make_repo(os.path.join(d, "app"))
            ws = os.path.join(d, "ws")
            os.makedirs(ws)
            path = os.path.join(ws, "token_usage.json")
            with open(path, "w") as f:
                json.dump(data, f)
            with open(path, "rb") as f:
                before = f.read()

            err = io.StringIO()
            with redirect_stderr(err):
                code = cli.main(["tokens", repo, "-q", "-o", ws],
                                homes={s.KEY: [] for s in src.SOURCES})
            text = err.getvalue()
            self.assertEqual(code, 2, text)
            self.assertEqual(text.count("\n"), 1, text)
            self.assertTrue(text.startswith("clocwork: "), text)
            self.assertNotIn("Traceback", text)
            for needle in needles:
                self.assertIn(needle, text)
            with open(path, "rb") as f:
                self.assertEqual(f.read(), before)

            with self.assertRaises(tu.ArchiveError) as raised:
                tu.load(path)
            message = str(raised.exception)
            self.assertTrue(message.startswith(path + " is "), message)
            for needle in needles:
                self.assertIn(needle, message)
            with open(path, "rb") as f:
                self.assertEqual(f.read(), before)

            with self.assertRaises(tu.ArchiveError) as raised:
                tu.save(path, {"2026-08-07": {"claude-code": entry(1)}})
            for needle in needles:
                self.assertIn(needle, str(raised.exception))
            with open(path, "rb") as f:
                self.assertEqual(f.read(), before)
            self.assertEqual(sorted(os.listdir(ws)), ["clocwork.json", "token_usage.json"])

    def test_a_version_2_archive_whose_days_are_a_list_is_refused(self):
        self.refuse({"version": 2, "days": [{"turns": 1}]},
                    "damaged version 2", "days is not a record of dates")
        with self.assertRaises(tu.ArchiveError) as raised:
            tu.convert(1, [{"turns": 1}])
        self.assertIn("days is not a record of dates", str(raised.exception))

    def test_a_version_2_day_that_is_a_list_is_refused(self):
        self.refuse({"version": 2, "days": {"2026-08-06": ["codex", _BARE]}},
                    "damaged version 2", "the record of 2026-08-06", "not a record of agents")

    def test_a_version_1_day_that_is_a_list_is_still_named_as_claude_code(self):
        # Version 1 has no agents of its own. The list is the Claude Code
        # record, and the refusal stays the one the older archives already use.
        with self.assertRaises(tu.ArchiveError) as raised:
            tu.convert(1, {"2026-08-06": ["turns"]})
        self.assertIn("the claude-code record of 2026-08-06 is not a record of turns and models",
                      str(raised.exception))

    def test_a_version_3_record_without_models_is_refused(self):
        self.refuse(_v3(_BARE), "damaged version 3", "the codex record of 2026-08-06", "lacks 'models'")
        with self.assertRaises(tu.ArchiveError) as raised:
            tu.convert(3, {"2026-08-06": {"codex": {"turns": 1, "models": ["m"]}}})
        self.assertIn("the codex record of 2026-08-06 is not a record of turns and models",
                      str(raised.exception))

    def test_a_version_3_commit_without_models_is_refused(self):
        self.refuse(_v3(None, {"at": 1}),
                    "damaged version 3", "the codex record of 2026-08-06",
                    "lacks 'models'", "for commit abc")

    def test_a_version_3_commit_without_at_is_refused(self):
        self.refuse(_v3(None, {"models": {}}),
                    "damaged version 3", "lacks 'at'", "for commit abc")
        # Both keys missing: the first one named is at, so the message cannot
        # be read as the record itself lacking models.
        with self.assertRaises(tu.ArchiveError) as raised:
            tu.convert(3, _v3(None, {})["days"])
        text = str(raised.exception)
        self.assertIn("lacks 'at'", text)
        self.assertNotIn("lacks 'models'", text)

    def test_a_version_3_tie_that_is_not_a_record_is_refused(self):
        # .items() on these would be the same traceback the missing keys were.
        models = {"m": _BUCKET}
        cases = (
            ({"turns": 1, "models": models, "commits": ["abc"]}, "is not a record of commits"),
            ({"turns": 1, "models": models, "commits": {"abc": ["at"]}},
             "the codex commit abc of 2026-08-06 is not a record of a time and models"),
            ({"turns": 1, "models": models, "commits": {"abc": {"at": 1, "models": ["m"]}}},
             "the codex commit abc of 2026-08-06 is not a record of a time and models"),
            ("not-a-day", "the record of 2026-08-06 is not a record of agents"),
        )
        for record, needle in cases:
            days = {"2026-08-06": {"codex": record}} if record != "not-a-day" else {"2026-08-06": record}
            with self.subTest(needle=needle):
                with self.assertRaises(tu.ArchiveError) as raised:
                    tu.convert(3, days)
                self.assertIn(needle, str(raised.exception))

    def test_a_sound_version_3_record_is_left_unchanged(self):
        models = {"m": _BUCKET}
        for record in ({"turns": 0, "models": {}},
                       {"models": {}},
                       {"models": {}, "commits": {}},
                       {"turns": 1, "models": models, "commits": {"abc": {"at": 1, "models": {}}}},
                       {"turns": 1, "models": models, "commits": {"abc": {"at": 1, "models": models}}}):
            with self.subTest(keys=sorted(record)):
                days = {"2026-08-06": {"codex": copy.deepcopy(record)}}
                before = copy.deepcopy(days)
                self.assertIs(tu.convert(3, days), days)
                self.assertEqual(days, before)
                with tempfile.TemporaryDirectory() as d:
                    path = os.path.join(d, "token_usage.json")
                    with open(path, "w") as f:
                        json.dump({"version": 3, "days": days}, f)
                    with open(path, "rb") as f:
                        raw = f.read()
                    self.assertEqual(tu.load(path), days)
                    with open(path, "rb") as f:
                        self.assertEqual(f.read(), raw)


if __name__ == "__main__":
    unittest.main()
