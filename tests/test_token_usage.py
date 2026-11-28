import json
import os
import tempfile
import types
import unittest

from clocwork import paths
from clocwork import sources as src
from clocwork import tokens as tu
from clocwork import ui
from tests.test_sources import turn, write_transcripts
from tests.ui_recorder import Recorder


C = {"input": 1, "output": 2, "cache_read": 3, "cache_write": 4}


def entry(output, model="claude-opus-5"):
    """One source's record for one day."""
    return {"turns": 1, "models": {model: {"unrecorded": {
        "turns": 1, "input": 0, "output": output, "cache_read": 0, "cache_write": 0}}}}


def claude_only(projects):
    """Homes that point Claude Code at `projects` and every other agent at
    nothing, so the machine's own logs never reach a test."""
    return {s.KEY: [] for s in src.SOURCES} | {"claude-code": [projects]}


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
                self.assertEqual(json.load(f)["version"], 2)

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
            self.write_raw(path, {"version": 1, "days": {"2026-08-06": entry(5)}})
            self.assertEqual(tu.load(path), {"2026-08-06": {"claude-code": entry(5)}})

    def test_upgrading_a_version_1_archive_keeps_every_day_total(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "token_usage.json")
            v1 = {"2026-08-06": entry(5), "2026-08-07": entry(11, model="claude-fable-5-1")}
            self.write_raw(path, {"version": 1, "days": v1})
            tu.save(path, tu.load(path))
            with open(path) as f:
                self.assertEqual(json.load(f)["version"], 2)
            self.assertEqual({date: tu.day_total(day) for date, day in tu.load(path).items()},
                             {"2026-08-06": 5, "2026-08-07": 11})

    def test_an_unknown_version_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "token_usage.json")
            for data in ({"version": 99, "days": {}}, {"days": {}}):
                with self.subTest(data=data):
                    self.write_raw(path, data)
                    with self.assertRaises(tu.ArchiveError):
                        tu.load(path)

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
            bad_data = {"2026-08-06": {"claude-code": {"turns": 1, "models": {"m": {"high": {"input": object()}}}}}}
            with self.assertRaises(TypeError):
                tu.save(path, bad_data)
            # Verify the original file is still intact
            self.assertEqual(tu.load(path), original)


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

    def test_a_count_that_is_not_an_integer_is_zero(self):
        # No agent writes these; every reader gives them the same meaning.
        self.assertEqual(tu.additive("ten", 1.5, True, [3]), tu.empty_counts())
        self.assertEqual(tu.inclusive(prompt="100", output=5, cached=2.0, cache_write=None),
                         {"input": 0, "output": 5, "cache_read": 0, "cache_write": 0})
        self.assertEqual(tu.inclusive(prompt=100, output=5, cached=False)["input"], 100)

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


if __name__ == "__main__":
    unittest.main()
