import json
import unittest

from clocwork import classify as cf
from clocwork import cloc as cl
from clocwork import ui
from tests.ui_recorder import Recorder

EXT_TEXT = """swift           Swift
md              Markdown
m               MATLAB/Mathematica/Objective-C/MUMPS/Mercury
h               C/C++ Header
sh              Bourne Shell
"""


DIFF_JSON = {
    "header": {"cloc_version": "2.10"},
    "added": {
        "App/Main.swift": {"blank": 1, "comment": 2, "code": 3, "nFiles": 0},
        "Tests/AppTests.swift": {"blank": 0, "comment": 1, "code": 2, "nFiles": 0},
        "README.md": {"blank": 1, "comment": 0, "code": 2, "nFiles": 0},
        "project.pbxproj": {"blank": 0, "comment": 0, "code": 0, "nFiles": 0},
    },
    "removed": {
        "App/Main.swift": {"blank": 0, "comment": 0, "code": 1, "nFiles": 0},
        "Tests/AppTests.swift": {"blank": 0, "comment": 0, "code": 0, "nFiles": 0},
        "README.md": {"blank": 0, "comment": 0, "code": 0, "nFiles": 0},
    },
    "modified": {"App/Main.swift": {"blank": 0, "comment": 4, "code": 0, "nFiles": 0}},
    "same": {},
    "SUM": {"added": {"code": 7}},
}

SNAPSHOT_FILE_JSON = {
    "header": {},
    "App/Main.swift": {"blank": 1, "comment": 2, "code": 3, "language": "Swift"},
    "Tests/AppTests.swift": {"blank": 0, "comment": 1, "code": 2, "language": "Swift"},
    "README.md": {"blank": 1, "comment": 0, "code": 2, "language": "Markdown"},
    "SUM": {"blank": 2, "comment": 3, "code": 7, "nFiles": 3},
}


class TestDiffRows(unittest.TestCase):
    def test_keeps_added_and_removed_files_only(self):
        rows = cl.diff_rows(DIFF_JSON)
        self.assertEqual(set(rows), {"added", "removed"})
        self.assertEqual(rows["added"]["App/Main.swift"], {"code": 3, "comment": 2, "blank": 1})
        self.assertEqual(rows["removed"]["App/Main.swift"], {"code": 1, "comment": 0, "blank": 0})
        self.assertNotIn("header", rows["added"])
        self.assertNotIn("SUM", rows["added"])
        self.assertNotIn("nFiles", rows["added"]["App/Main.swift"])

    def test_empty(self):
        self.assertEqual(cl.diff_rows({}), {"added": {}, "removed": {}})


class TestClassifyRows(unittest.TestCase):
    def setUp(self):
        self.table = cf.parse_extension_table(EXT_TEXT)
        self.rows = cl.diff_rows(DIFF_JSON)

    def test_sums_added_and_removed_per_language(self):
        lines, tests = cl.classify_rows(self.rows, self.table, cf.DEFAULT_RULES)
        self.assertEqual(lines["Swift"], [5, 1, 3, 0, 1, 0])
        self.assertEqual(lines["Markdown"], [2, 0, 0, 0, 1, 0])

    def test_test_files_are_summed_separately(self):
        _, tests = cl.classify_rows(self.rows, self.table, cf.DEFAULT_RULES)
        self.assertEqual(tests, {"Swift": [2, 0, 1, 0, 0, 0]})

    def test_zero_rows_and_modified_are_ignored(self):
        lines, _ = cl.classify_rows(self.rows, self.table, cf.DEFAULT_RULES)
        self.assertNotIn(cf.OTHER, lines)          # pbxproj had all zeros
        self.assertEqual(lines["Swift"][2], 3)     # modified comment lines not added

    def test_reclassification_without_remeasuring(self):
        # Same rows, changed rules, changed result: the point of caching per file.
        _, before = cl.classify_rows(self.rows, self.table, cf.DEFAULT_RULES)
        _, after = cl.classify_rows(self.rows, self.table, cf.TestRules(include=["App/**"]))
        self.assertEqual(before, {"Swift": [2, 0, 1, 0, 0, 0]})
        self.assertEqual(after, {"Swift": [5, 1, 3, 0, 1, 0]})

    def test_changed_language_table_reclassifies_too(self):
        lines, _ = cl.classify_rows(self.rows, {"swift": "Swift", "md": "Text"}, cf.DEFAULT_RULES)
        self.assertEqual(lines["Text"], [2, 0, 0, 0, 1, 0])

    def test_empty(self):
        self.assertEqual(cl.classify_rows(cl.diff_rows({}), self.table, cf.DEFAULT_RULES), ({}, {}))

    def test_an_uncounted_path_is_left_out(self):
        table = dict(self.table, **{cf.path_key("App/Main.swift"): cf.UNCOUNTED})
        lines, _ = cl.classify_rows(self.rows, table, cf.DEFAULT_RULES)
        self.assertNotIn(cf.UNCOUNTED, lines)
        self.assertNotEqual(lines, cl.classify_rows(self.rows, self.table, cf.DEFAULT_RULES)[0])


class TestRenameAdjustments(unittest.TestCase):
    """At a rename that changes language, the rows cloc gave the old path are
    replaced by the whole file leaving the old name and arriving at the new."""

    OLD = {"code": 2, "comment": 2, "blank": 1}
    NEW = {"code": 5, "comment": 0, "blank": 1}

    def test_adjustments_are_grouped_by_commit(self):
        adj = cl.rename_adjustments([("c1", "a.rst", "a.inc", self.OLD, self.NEW),
                                     ("c1", "b.txt", "b.md", None, self.NEW),
                                     ("c2", "x.py", "x.rb", self.NEW, None)])
        self.assertEqual(adj, {
            "c1": ({"a.rst", "a.inc", "b.txt", "b.md"}, {"a.inc": self.NEW, "b.md": self.NEW}, {"a.rst": self.OLD}),
            "c2": ({"x.py", "x.rb"}, {}, {"x.py": self.NEW}),
        })

    def test_rows_for_the_renamed_paths_are_replaced_and_the_rest_kept(self):
        rows = {"added": {"a.rst": {"code": 1, "comment": 0, "blank": 0},
                          "other.py": {"code": 3, "comment": 0, "blank": 0}},
                "removed": {"a.rst": {"code": 0, "comment": 1, "blank": 0}}}
        adj = cl.rename_adjustments([("c", "a.rst", "a.inc", self.OLD, self.NEW)])["c"]
        self.assertEqual(cl.adjust_rows(rows, adj), {
            "added": {"other.py": {"code": 3, "comment": 0, "blank": 0}, "a.inc": self.NEW},
            "removed": {"a.rst": self.OLD},
        })
        # The rows passed in, which are the cache's, are left as they were.
        self.assertEqual(rows["added"]["a.rst"], {"code": 1, "comment": 0, "blank": 0})

    def test_names_swapped_in_one_commit_each_get_both_sides(self):
        a, b = {"code": 1, "comment": 0, "blank": 0}, {"code": 4, "comment": 0, "blank": 0}
        adj = cl.rename_adjustments([("c", "p.md", "p.txt", a, a), ("c", "p.txt", "p.md", b, b)])["c"]
        self.assertEqual(cl.adjust_rows({"added": {"p.md": b}, "removed": {}}, adj),
                         {"added": {"p.txt": a, "p.md": b}, "removed": {"p.md": a, "p.txt": b}})

    def test_classified_the_old_name_loses_what_the_new_name_gains(self):
        table = {"rst": "reStructuredText", "inc": "BitBake"}
        adj = cl.rename_adjustments([("c", "a.rst", "a.inc", self.OLD, self.NEW)])["c"]
        lines, _ = cl.classify_rows(cl.adjust_rows({"added": {}, "removed": {}}, adj), table, cf.DEFAULT_RULES)
        self.assertEqual(lines, {"BitBake": [5, 0, 0, 0, 1, 0], "reStructuredText": [0, 2, 0, 2, 0, 1]})


class TestParseSnapshots(unittest.TestCase):
    def test_by_language_sums_the_files_by_the_language_cloc_gave_each(self):
        snap = cl.parse_snapshot_by_language(SNAPSHOT_FILE_JSON)
        self.assertEqual(snap, {"Swift": {"code": 5, "comment": 3, "blank": 1},
                                "Markdown": {"code": 2, "comment": 0, "blank": 1}})

    def test_listing_the_files_of_a_missing_revision_is_an_error(self):
        with tempfile.TemporaryDirectory() as d:
            subprocess.run(["git", "init", "-q", d], check=True)
            with self.assertRaises(cl.ClocError):
                cl.regular_files(d, "no-such-rev")

    def test_only_regular_files_stay_in_the_report(self):
        report = {"header": {}, "a.md": {"code": 1, "language": "Markdown"},
                  "link.md": {"code": 1, "language": "Markdown"}, "SUM": {"code": 2}}
        self.assertEqual(cl.only_files(report, {"a.md", "tool"}), {"header": {}, "a.md": report["a.md"]})

    def test_by_file_leaves_an_uncounted_path_out(self):
        table = dict(cf.parse_extension_table(EXT_TEXT), **{cf.path_key("README.md"): cf.UNCOUNTED})
        all_files, _ = cl.parse_snapshot_by_file(SNAPSHOT_FILE_JSON, table)
        self.assertEqual(set(all_files), {"Swift"})

    def test_by_file_splits_tests(self):
        table = cf.parse_extension_table(EXT_TEXT)
        all_files, tests = cl.parse_snapshot_by_file(SNAPSHOT_FILE_JSON, table)
        self.assertEqual(all_files["Swift"], {"code": 5, "comment": 3, "blank": 1})
        self.assertEqual(all_files["Markdown"], {"code": 2, "comment": 0, "blank": 1})
        self.assertEqual(tests, {"Swift": {"code": 2, "comment": 1, "blank": 0}})


import concurrent.futures
import os
import shutil
import subprocess
import tempfile
import threading
import time
from unittest import mock

from tests import repo_fixture as fx

HAVE_CLOC = shutil.which("cloc") is not None


class TestCache(unittest.TestCase):
    ROWS = {"added": {"a.swift": {"code": 1, "comment": 0, "blank": 0}}, "removed": {}}

    def test_roundtrip_and_atomic_write_creating_the_directory(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "key", "cache.json")      # ~/.cache/clocwork/<key>/ does not exist yet
            c = cl.Cache(p)
            self.assertIsNone(c.get("abc"))
            c.put("abc", self.ROWS)
            self.assertEqual(c.dirty, 1)
            c.save()
            self.assertEqual(c.dirty, 0)
            self.assertFalse(os.path.exists(p + ".tmp"))
            with open(p) as f:
                self.assertEqual(json.load(f)["version"], 4)
            self.assertEqual(cl.Cache(p).get("abc"), self.ROWS)

    def test_version_3_rows_are_held_back_until_adopted(self):
        # A version 3 row may hold a miscount (a diff pass that timed out, or
        # the files past the first 1,000 of a commit), so it is not served
        # until the caller has checked it.
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "cache.json")
            with open(p, "w") as f:
                json.dump({"version": 3, "commits": {"good": self.ROWS, "bad": {"added": {}, "removed": {}}}}, f)
            c = cl.Cache(p)
            self.assertIsNone(c.get("good"))
            self.assertEqual(c.legacy, {"good": self.ROWS, "bad": {"added": {}, "removed": {}}})
            c.adopt("good")
            self.assertEqual(c.get("good"), self.ROWS)
            self.assertEqual(c.dirty, 1)
            self.assertNotIn("good", c.legacy)
            c.save()
            with open(p) as f:
                self.assertEqual(json.load(f), {"version": 4, "commits": {"good": self.ROWS}})
            again = cl.Cache(p)
            self.assertEqual((again.get("good"), again.get("bad"), again.legacy), (self.ROWS, None, {}))

    def test_a_cache_of_this_version_holds_nothing_back(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "cache.json")
            c = cl.Cache(p)
            c.put("abc", self.ROWS)
            c.save()
            self.assertEqual(cl.Cache(p).legacy, {})
            self.assertEqual(cl.Cache(os.path.join(d, "none.json")).legacy, {})

    def test_version_2_is_discarded(self):
        # Per-language aggregates cannot be turned back into per-file rows.
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "cache.json")
            with open(p, "w") as f:
                json.dump({"version": 2, "commits": {"x": {"lines": {"Swift": [1, 0, 0, 0, 0, 0]}, "test_lines": {}}}}, f)
            self.assertIsNone(cl.Cache(p).get("x"))

    def test_corrupt_cache_file_starts_empty(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "cache.json")
            with open(p, "w") as f:
                f.write("{not valid json at all")
            self.assertIsNone(cl.Cache(p).get("x"))


class TestDiffCommit(unittest.TestCase):
    """How cloc is asked for one commit's rows, with cloc and git stood in for."""

    PART = {"added": {}, "removed": {}}

    def run_with(self, files, repo="/nowhere", pairs=()):
        calls = []

        def fake_cloc(args, cwd):
            listing = [a for a in args if a.startswith("--list-file=")]
            names = None
            if listing:
                with open(listing[0].split("=", 1)[1], encoding="utf-8", errors="surrogateescape") as f:
                    names = f.read().split("\n")[:-1]
            calls.append((args, names))
            counted = names if names is not None else files
            return {"added": {n: {"code": 1, "comment": 0, "blank": 0} for n in counted}, "removed": {}}

        with mock.patch.object(cl, "changed_files", return_value=list(files)), \
                mock.patch.object(cl, "renamed_pairs", return_value=list(pairs)), \
                mock.patch.object(cl, "run_cloc", side_effect=fake_cloc):
            rows = cl.diff_commit(repo, "p" * 40, "c" * 40)
        return rows, calls

    def test_cloc_receives_quote_path_off_without_losing_git_settings(self):
        env = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "log.showRoot",
               "GIT_CONFIG_VALUE_0": "false"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch("clocwork.cloc.subprocess.run", return_value=subprocess.CompletedProcess([], 0, "{}", "")) as ran:
            cl.run_cloc([], "/nowhere")
        actual = ran.call_args.kwargs["env"]
        self.assertEqual(actual["GIT_CONFIG_COUNT"], "2")
        self.assertEqual(actual["GIT_CONFIG_KEY_0"], "log.showRoot")
        self.assertEqual(actual["GIT_CONFIG_VALUE_0"], "false")
        self.assertEqual(actual["GIT_CONFIG_KEY_1"], "core.quotePath")
        self.assertEqual(actual["GIT_CONFIG_VALUE_1"], "false")

    def test_no_diff_pass_may_time_out(self):
        # cloc gives a pass 10 seconds by default; one that runs out leaves a
        # wrong row behind and says nothing.
        rows, calls = self.run_with(["a.swift"])
        (args, names), = calls
        self.assertEqual(args, ["--git", "--diff", "--by-file", "--diff-timeout", "0", "p" * 40, "c" * 40])
        self.assertIsNone(names)
        self.assertEqual(set(rows["added"]), {"a.swift"})

    def test_a_root_commit_is_diffed_against_the_empty_tree(self):
        with mock.patch.object(cl, "changed_files", return_value=["a.swift"]) as listed, \
                mock.patch.object(cl, "run_cloc", return_value=self.PART) as ran:
            cl.diff_commit("/nowhere", None, "c" * 40)
        listed.assert_called_once_with("/nowhere", cl.EMPTY_TREE, "c" * 40)
        self.assertEqual(ran.call_args.args[0][-2:], [cl.EMPTY_TREE, "c" * 40])

    def test_as_many_files_as_one_run_takes_go_in_one_run(self):
        files = [f"f{i:04}.swift" for i in range(cl.MAX_DIFF_FILES)]
        rows, calls = self.run_with(files)
        self.assertEqual(len(calls), 1)
        self.assertIsNone(calls[0][1])
        self.assertEqual(len(rows["added"]), cl.MAX_DIFF_FILES)

    def test_a_commit_of_more_files_is_measured_in_pieces(self):
        # cloc loses the files past the first 1,000 on macOS: it joins its
        # archives with `tar -A`, which bsdtar does not have.
        files = [f"f{i:04}.swift" for i in range(2 * cl.MAX_DIFF_FILES + 1)]
        rows, calls = self.run_with(files)
        self.assertEqual([len(names) for _, names in calls], [cl.MAX_DIFF_FILES, cl.MAX_DIFF_FILES, 1])
        self.assertEqual([n for _, names in calls for n in names], files)       # each file once, none lost
        for args, _ in calls:
            self.assertEqual(args[:5], ["--git", "--diff", "--by-file", "--diff-timeout", "0"])
            self.assertEqual(args[-2:], ["p" * 40, "c" * 40])
        self.assertEqual(set(rows["added"]), set(files))
        self.assertEqual(rows["removed"], {})

    def test_the_pieces_rows_are_merged_section_by_section(self):
        files = [f"f{i:04}.swift" for i in range(cl.MAX_DIFF_FILES + 1)]
        parts = iter([{"added": {"a": {"code": 1, "comment": 0, "blank": 0}}, "removed": {"b": {"code": 2, "comment": 0, "blank": 0}}},
                      {"added": {"c": {"code": 3, "comment": 0, "blank": 0}}, "removed": {}}])
        with mock.patch.object(cl, "changed_files", return_value=files), \
                mock.patch.object(cl, "renamed_pairs", return_value=[]), \
                mock.patch.object(cl, "run_cloc", side_effect=lambda args, cwd: next(parts)):
            rows = cl.diff_commit("/nowhere", "p" * 40, "c" * 40)
        self.assertEqual(rows, {"added": {"a": {"code": 1, "comment": 0, "blank": 0}, "c": {"code": 3, "comment": 0, "blank": 0}},
                                "removed": {"b": {"code": 2, "comment": 0, "blank": 0}}})

    def test_a_name_a_list_file_cannot_carry_keeps_the_commit_in_one_run(self):
        # cloc reads the list a line at a time, skips a blank line and one
        # that starts with #, and holds each name against git's own listing
        # of the tree, where git quotes control characters, quotes and
        # backslashes, and cloc drops trailing space. A name
        # that fails to match is left out without a word, so such a commit
        # is not measured in pieces.
        many = [f"f{i:04}.swift" for i in range(cl.MAX_DIFF_FILES)]
        for name in ("two\nlines.swift", "# heading.md", "   ", "ends in a return.md\r",
                     'a "quoted" name.md', "back\\slash.md", "tab\there.md", "trailing space.md "):
            with self.subTest(name=name):
                _, calls = self.run_with(many + [name])
                self.assertEqual([names for _, names in calls], [None])
        for name in ("caf\u00e9.md", "na\u00efve dir/a.py", "with space.md", " leading.md", "trailing .md",
                     "a#b.md", "it's.md", "(a) [b] {c} $d & e.md"):
            with self.subTest(name=name):
                _, calls = self.run_with(many + [name])
                self.assertEqual(len(calls), 2)
                self.assertEqual(calls[1][1], [name])

    def test_a_renamed_file_keeps_both_its_names_in_one_piece(self):
        # cloc pairs a renamed file's two names and reports the edit between
        # them; apart, each would be a whole file removed or added.
        files = [f"f{i:04}.swift" for i in range(cl.MAX_DIFF_FILES + 2)]
        first, last = files[0], files[-1]
        _, calls = self.run_with(files, pairs=[(first, last), (files[cl.MAX_DIFF_FILES - 1], files[cl.MAX_DIFF_FILES])])
        pieces = [names for _, names in calls]
        self.assertEqual(sorted(n for names in pieces for n in names), files)            # each file once
        self.assertTrue(all(len(names) <= cl.MAX_DIFF_FILES for names in pieces))
        for old, new in ((first, last), (files[cl.MAX_DIFF_FILES - 1], files[cl.MAX_DIFF_FILES])):
            self.assertEqual([old in names for names in pieces], [new in names for names in pieces], (old, new))

    def test_a_pair_is_a_piece_of_its_own_when_a_piece_takes_one_file(self):
        with mock.patch.object(cl, "MAX_DIFF_FILES", 1):
            _, calls = self.run_with(["a.md", "b.md", "c.md"], pairs=[("a.md", "c.md")])
        self.assertEqual([names for _, names in calls], [["a.md", "c.md"], ["b.md"]])

    def test_a_name_that_is_a_directory_in_the_work_tree_keeps_the_commit_in_one_run(self):
        # cloc takes a listed name that is a directory where it runs as
        # every file under it, which would count those files in two pieces.
        with tempfile.TemporaryDirectory() as d:
            os.mkdir(os.path.join(d, "docs"))
            many = [f"f{i:04}.swift" for i in range(cl.MAX_DIFF_FILES)]
            _, calls = self.run_with(many + ["docs"], repo=d)
            self.assertEqual([names for _, names in calls], [None])
            _, calls = self.run_with(many + ["docs.md"], repo=d)
            self.assertEqual(len(calls), 2)


class TestMatrixOrder(unittest.TestCase):
    TABLE = {"swift": "Swift", "md": "Markdown"}

    def test_languages_are_sorted_whatever_order_cloc_listed_the_files(self):
        # cloc's by-file output follows Perl hash order and differs between two
        # runs over the same commit; the matrices must not, or the workspace
        # file churns on every run and two runs cannot be compared byte for byte.
        counts = {"code": 1, "comment": 0, "blank": 0}
        forward = {"added": {"z.swift": counts, "a.md": counts}, "removed": {}}
        backward = {"added": {"a.md": counts, "z.swift": counts}, "removed": {}}
        for rows in (forward, backward):
            lines, _ = cl.classify_rows(rows, self.TABLE, cf.DEFAULT_RULES)
            self.assertEqual(list(lines), ["Markdown", "Swift"])


class TestMeasureCommits(unittest.TestCase):
    COMMITS = [
        {"hash": "a", "parent": None, "is_merge": False},
        {"hash": "b", "parent": "a", "is_merge": False},
        {"hash": "m", "parent": "b", "is_merge": True},
        {"hash": "c", "parent": "m", "is_merge": False},
    ]

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cache = cl.Cache(os.path.join(self.tmp.name, "cache.json"))
        self.calls = []

    def tearDown(self):
        self.tmp.cleanup()

    TABLE = {"swift": "Swift"}

    def differ(self, repo, parent, commit):
        self.calls.append((parent, commit))
        if commit == "b" and getattr(self, "fail_b", False):
            raise cl.ClocError("boom")
        return {"added": {"a.swift": {"code": 1, "comment": 0, "blank": 0}}, "removed": {}}

    def measure(self, **kw):
        return cl.measure_commits("/nowhere", self.COMMITS, self.cache, self.TABLE, cf.DEFAULT_RULES,
                                  differ=self.differ, report=ui.Reporter(), **kw)

    def test_cap_leaves_pending_and_skips_merges(self):
        res = self.measure(max_commits=2)
        self.assertEqual([c for _, c in self.calls], ["a", "b"])
        self.assertEqual(self.calls[0][0], cl.EMPTY_TREE)      # root diffed against the empty tree
        self.assertEqual(sorted(res.measured), ["a", "b"])
        self.assertEqual(res.measured["a"], ({"Swift": [1, 0, 0, 0, 0, 0]}, {}))   # classified, not raw rows
        self.assertEqual(res.pending, ["c"])
        self.assertEqual(res.failed, [])

    def test_second_run_uses_cache(self):
        self.measure()
        self.calls.clear()
        res = self.measure()
        self.assertEqual(self.calls, [])
        self.assertEqual(sorted(res.measured), ["a", "b", "c"])
        self.assertEqual(res.measured["c"], ({"Swift": [1, 0, 0, 0, 0, 0]}, {}))

    def test_cached_rows_are_reclassified_with_the_rules_of_this_run(self):
        self.measure()
        self.calls.clear()
        res = cl.measure_commits("/nowhere", self.COMMITS, self.cache, self.TABLE, cf.TestRules(include=["*.swift"]),
                                 differ=self.differ, report=ui.Reporter())
        self.assertEqual(self.calls, [])
        self.assertEqual(res.measured["a"][1], {"Swift": [1, 0, 0, 0, 0, 0]})

    def test_adjustments_apply_to_fresh_and_cached_rows_but_not_to_the_cache(self):
        table = {"swift": "Swift", "md": "Markdown"}
        adj = cl.rename_adjustments([("b", "a.swift", "a.md", {"code": 1, "comment": 0, "blank": 0},
                                      {"code": 2, "comment": 0, "blank": 0})])
        expected = {"Markdown": [2, 0, 0, 0, 0, 0], "Swift": [0, 1, 0, 0, 0, 0]}
        for run in ("fresh", "cached"):
            with self.subTest(run=run):
                res = cl.measure_commits("/nowhere", self.COMMITS, self.cache, table, cf.DEFAULT_RULES,
                                         differ=self.differ, report=ui.Reporter(), adjustments=adj)
                self.assertEqual(res.measured["b"], (expected, {}))
                self.assertEqual(res.measured["a"], ({"Swift": [1, 0, 0, 0, 0, 0]}, {}))
                self.assertEqual(self.cache.get("b"), self.differ("/nowhere", "a", "b"))

    def test_failure_is_reported_and_not_cached(self):
        self.fail_b = True
        res = self.measure()
        self.assertEqual(res.failed, ["b"])
        self.assertIsNone(self.cache.get("b"))
        self.assertIn("a", res.measured)

    def test_jobs_run_differs_at_the_same_time(self):
        # The first two calls meet at a two-party barrier, which only opens
        # when both are in flight at once. Under a single worker the second
        # party never arrives, the wait times out, and the test fails.
        barrier = threading.Barrier(2, timeout=5)
        lock = threading.Lock()
        arrivals = []

        def differ(repo, parent, commit):
            with lock:
                arrivals.append(commit)
                k = len(arrivals)
            if k <= 2:
                barrier.wait()
            return self.differ(repo, parent, commit)

        res = cl.measure_commits("/nowhere", self.COMMITS, self.cache, self.TABLE, cf.DEFAULT_RULES,
                                 differ=differ, report=ui.Reporter(), jobs=2)
        self.assertEqual(sorted(res.measured), ["a", "b", "c"])
        self.assertFalse(barrier.broken)

    def test_parallel_run_matches_the_serial_run(self):
        commits = self.COMMITS + [{"hash": "d", "parent": "c", "is_merge": False}]

        def differ(repo, parent, commit):
            if commit == "a":
                time.sleep(0.05)          # so a later failure ("d") completes first
            if commit in ("a", "d"):
                raise cl.ClocError("boom")
            return self.differ(repo, parent, commit)

        def measure(cache, jobs):
            return cl.measure_commits("/nowhere", commits, cache, self.TABLE, cf.DEFAULT_RULES,
                                      differ=differ, report=ui.Reporter(), jobs=jobs)

        serial_cache = cl.Cache(os.path.join(self.tmp.name, "serial.json"))
        serial = measure(serial_cache, 1)
        parallel_cache = cl.Cache(os.path.join(self.tmp.name, "parallel.json"))
        parallel = measure(parallel_cache, 4)
        self.assertEqual(serial.failed, ["a", "d"])       # history order, not completion order
        self.assertEqual(parallel, serial)
        self.assertEqual(parallel_cache.entries, serial_cache.entries)

    def test_interrupt_saves_what_was_measured_and_cancels_the_queue(self):
        commits = [{"hash": f"c{i:02d}", "parent": None, "is_merge": False} for i in range(50)]
        called = []

        def differ(repo, parent, commit):
            called.append(commit)
            if commit == "c01":
                time.sleep(0.05)          # so c00's result is consumed before this one lands
                raise KeyboardInterrupt
            time.sleep(0.001)             # let the main thread in to cancel what is still queued
            return {"added": {"a.swift": {"code": 1, "comment": 0, "blank": 0}}, "removed": {}}

        with self.assertRaises(KeyboardInterrupt):
            cl.measure_commits("/nowhere", commits, self.cache, self.TABLE, cf.DEFAULT_RULES,
                               differ=differ, report=ui.Reporter(), jobs=1)
        self.assertNotIn("c49", called)                                  # the queue was cancelled
        self.assertIsNotNone(cl.Cache(self.cache.path).get("c00"))       # the flush happened on the way out

    def test_jobs_still_running_at_an_interrupt_are_kept(self):
        commits = [{"hash": "slow", "parent": None, "is_merge": False},
                   {"hash": "boom", "parent": None, "is_merge": False}]

        def differ(repo, parent, commit):
            if commit == "boom":
                raise KeyboardInterrupt
            time.sleep(0.1)               # in flight when the interrupt lands; finishes during the join
            return {"added": {"a.swift": {"code": 1, "comment": 0, "blank": 0}}, "removed": {}}

        with self.assertRaises(KeyboardInterrupt):
            cl.measure_commits("/nowhere", commits, self.cache, self.TABLE, cf.DEFAULT_RULES,
                               differ=differ, report=ui.Reporter(), jobs=2)
        self.assertIsNotNone(cl.Cache(self.cache.path).get("slow"))      # not thrown away, not re-measured next run

    def test_a_job_failing_during_the_shutdown_is_not_reported(self):
        # On a terminal Ctrl-C the in-flight cloc processes die with the run.
        # Their failures are noise while the user is aborting, and the next
        # run retries them, so the shutdown keeps results and says nothing.
        commits = [{"hash": "dying", "parent": None, "is_merge": False},
                   {"hash": "boom", "parent": None, "is_merge": False}]
        rec = Recorder()

        def differ(repo, parent, commit):
            if commit == "boom":
                raise KeyboardInterrupt
            time.sleep(0.1)
            raise cl.ClocError("cloc exited with -2")

        with self.assertRaises(KeyboardInterrupt):
            cl.measure_commits("/nowhere", commits, self.cache, self.TABLE, cf.DEFAULT_RULES,
                               differ=differ, report=rec, jobs=2)
        self.assertEqual([w for w in rec.of("warn") if "failed" in w], [])

    def test_progress_and_failures_are_reported(self):
        commits = [{"hash": f"c{i:02d}", "parent": None, "is_merge": False} for i in range(3)]

        def differ(repo, parent, commit):
            if commit == "c01":
                raise cl.ClocError("cloc exited with 2")
            return {"added": {"a.swift": {"code": 1, "comment": 0, "blank": 0}}, "removed": {}}

        rec = Recorder()
        cl.measure_commits("/nowhere", commits, self.cache, self.TABLE, cf.DEFAULT_RULES,
                           differ=differ, report=rec, jobs=1)
        self.assertEqual(rec.of("warn"), ["cloc failed on c01: cloc exited with 2"])
        # A failed commit is processed too, so the bar reaches its end.
        self.assertEqual([e[1:] for e in rec.events if e[0] == "progress"], [(1, 3), (2, 3), (3, 3)])

    def test_a_second_interrupt_during_the_join_keeps_what_was_recorded(self):
        # The join waits for in-flight cloc runs; a second Ctrl-C there ends
        # the finally block early, so the save has to come before the join.
        commits = [{"hash": "c00", "parent": None, "is_merge": False},
                   {"hash": "boom", "parent": None, "is_merge": False}]

        def differ(repo, parent, commit):
            if commit == "boom":
                time.sleep(0.05)          # so c00 is recorded before this lands
                raise KeyboardInterrupt
            return {"added": {"a.swift": {"code": 1, "comment": 0, "blank": 0}}, "removed": {}}

        original = concurrent.futures.ThreadPoolExecutor.shutdown

        def interrupted_shutdown(pool, *args, **kwargs):
            original(pool, *args, **kwargs)
            raise KeyboardInterrupt       # the second Ctrl-C, landing while the pool joins its workers

        concurrent.futures.ThreadPoolExecutor.shutdown = interrupted_shutdown
        try:
            with self.assertRaises(KeyboardInterrupt):
                cl.measure_commits("/nowhere", commits, self.cache, self.TABLE, cf.DEFAULT_RULES,
                                   differ=differ, report=ui.Reporter(), jobs=1)
        finally:
            concurrent.futures.ThreadPoolExecutor.shutdown = original
        self.assertIsNotNone(cl.Cache(self.cache.path).get("c00"))


@unittest.skipUnless(HAVE_CLOC, "cloc not installed")
class TestRealCloc(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.hashes = fx.make_repo(cls.tmp.name)
        cls.table = cl.load_extension_table()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_diff_root_commit(self):
        lines, tests = cl.classify_rows(cl.diff_commit(self.tmp.name, None, self.hashes[0]), self.table, cf.DEFAULT_RULES)
        self.assertEqual(lines, {"Swift": fx.SWIFT_ROW_1, "Markdown": fx.MARKDOWN_ROW_1})
        self.assertEqual(tests, {})

    def test_diff_with_test_file(self):
        lines, tests = cl.classify_rows(cl.diff_commit(self.tmp.name, self.hashes[0], self.hashes[1]), self.table, cf.DEFAULT_RULES)
        self.assertEqual(lines, {"Swift": fx.SWIFT_ROW_2})
        self.assertEqual(tests, {"Swift": fx.SWIFT_TEST_ROW_2})

    def test_changed_files_lists_what_differs_between_two_trees(self):
        self.assertEqual(sorted(cl.changed_files(self.tmp.name, cl.EMPTY_TREE, self.hashes[0])), ["App/main.swift", "README.md"])
        self.assertEqual(sorted(cl.changed_files(self.tmp.name, self.hashes[0], self.hashes[1])),
                         ["App/main.swift", "Tests/AppTests.swift"])

    def test_changed_files_of_a_missing_revision_is_an_error(self):
        with self.assertRaises(cl.ClocError):
            cl.changed_files(self.tmp.name, cl.EMPTY_TREE, "0" * 40)

    def test_unicode_names_are_measured_in_whole_and_pieces(self):
        with tempfile.TemporaryDirectory() as d:
            fx._git(d, "init", "-q", "-b", "main")
            fx._write(d, "plain.py", "x = 1\n")
            fx._git(d, "add", ".")
            fx._git(d, "commit", "-q", "-m", "one")
            first = fx._git(d, "rev-parse", "HEAD")
            fx._write(d, "caf\u00e9.swift", "let x = 1\n")
            fx._write(d, "plain.py", "x = 1\ny = 2\n")
            fx._git(d, "add", ".")
            fx._git(d, "commit", "-q", "-m", "two")
            second = fx._git(d, "rev-parse", "HEAD")
            fx._write(d, "caf\u00e9.swift", "let x = 1\nlet y = 2\n")
            fx._git(d, "commit", "-q", "-am", "three")
            third = fx._git(d, "rev-parse", "HEAD")
            whole = cl.diff_commit(d, first, second)
            self.assertEqual(whole["added"]["caf\u00e9.swift"]["code"], 1)
            self.assertEqual(whole["added"]["plain.py"]["code"], 1)
            with mock.patch.object(cl, "MAX_DIFF_FILES", 1), \
                    mock.patch.object(cl, "run_cloc", wraps=cl.run_cloc) as ran:
                pieces = cl.diff_commit(d, first, second)
            self.assertEqual(ran.call_count, 2)
            self.assertEqual(pieces, whole)
            self.assertEqual(cl.diff_commit(d, second, third)["added"]["caf\u00e9.swift"]["code"], 1)

    def test_a_commit_measured_in_pieces_gives_the_rows_of_one_run(self):
        # The real cloc, one file to a piece: an added file, a changed one,
        # a removed one, and names with a space and a quote.
        with tempfile.TemporaryDirectory() as d:
            fx._git(d, "init", "-q", "-b", "main")
            fx._write(d, "App/main.swift", fx.SWIFT_V1)
            fx._write(d, "old notes.md", fx.README)
            fx._write(d, "gone.md", fx.NOTES)
            fx._git(d, "add", ".")
            fx._git(d, "commit", "-q", "-m", "one")
            first = fx._git(d, "rev-parse", "HEAD")
            fx._write(d, "App/main.swift", fx.SWIFT_V2)
            fx._write(d, "it's new.md", fx.README)
            fx._write(d, "Tests/new test.swift", fx.TEST_SWIFT)
            os.remove(os.path.join(d, "gone.md"))
            fx._git(d, "add", "-A")
            fx._git(d, "commit", "-q", "-m", "two")
            second = fx._git(d, "rev-parse", "HEAD")
            for parent, commit, files in ((None, first, 3), (first, second, 4)):
                whole = cl.diff_commit(d, parent, commit)
                with mock.patch.object(cl, "MAX_DIFF_FILES", 1), \
                        mock.patch.object(cl, "run_cloc", wraps=cl.run_cloc) as ran:
                    pieces = cl.diff_commit(d, parent, commit)
                self.assertEqual(ran.call_count, files)
                self.assertEqual(pieces, whole)
            self.assertEqual(whole["added"]["Tests/new test.swift"], {"code": 2, "comment": 1, "blank": 0})
            self.assertEqual(whole["added"]["it's new.md"], {"code": 2, "comment": 0, "blank": 1})
            self.assertEqual(whole["removed"]["gone.md"], {"code": 1, "comment": 0, "blank": 0})
            self.assertEqual(whole["added"]["App/main.swift"], {"code": 0, "comment": 1, "blank": 0})

    def moved_directory(self, d):
        """Four files of twenty lines moved from a/ to b/, each with a line added."""
        fx._git(d, "init", "-q", "-b", "main")
        for i in range(4):
            fx._write(d, f"a/m{i}.py", "".join(f"x{n} = {i}\n" for n in range(20)))
        fx._git(d, "add", ".")
        fx._git(d, "commit", "-q", "-m", "one")
        first = fx._git(d, "rev-parse", "HEAD")
        fx._git(d, "mv", "a", "b")
        for i in range(4):
            with open(os.path.join(d, f"b/m{i}.py"), "a") as f:
                f.write("y = 1\n")
        fx._git(d, "commit", "-q", "-am", "two")
        return first, fx._git(d, "rev-parse", "HEAD")

    def test_renamed_pairs_are_the_files_git_calls_renamed(self):
        with tempfile.TemporaryDirectory() as d:
            first, second = self.moved_directory(d)
            self.assertEqual(sorted(cl.renamed_pairs(d, first, second)), [(f"a/m{i}.py", f"b/m{i}.py") for i in range(4)])
            self.assertEqual(cl.renamed_pairs(d, cl.EMPTY_TREE, first), [])
            with self.assertRaises(cl.ClocError):
                cl.renamed_pairs(d, first, "0" * 40)

    def test_a_moved_directory_measured_in_pieces_gives_the_rows_of_one_run(self):
        # One run reports four added lines under the old names. Old and new
        # names in different pieces would give 80 lines removed and 84 added.
        with tempfile.TemporaryDirectory() as d:
            first, second = self.moved_directory(d)
            whole = cl.diff_commit(d, first, second)
            self.assertEqual(whole, {"added": {f"a/m{i}.py": {"code": 1, "comment": 0, "blank": 0} for i in range(4)},
                                     "removed": {f"a/m{i}.py": {"code": 0, "comment": 0, "blank": 0} for i in range(4)}})
            for size, runs in ((4, 2), (1, 4)):
                with self.subTest(size=size), mock.patch.object(cl, "MAX_DIFF_FILES", size), \
                        mock.patch.object(cl, "run_cloc", wraps=cl.run_cloc) as ran:
                    self.assertEqual(cl.diff_commit(d, first, second), whole)
                    self.assertEqual(ran.call_count, runs)

    def test_snapshot(self):
        by_lang, all_files, tests = cl.snapshot(self.tmp.name, "HEAD", self.table)
        self.assertEqual(by_lang, {"Swift": fx.HEAD_SWIFT, "Markdown": fx.HEAD_MARKDOWN})
        self.assertEqual(all_files, by_lang)
        self.assertEqual(tests, {"Swift": fx.HEAD_TEST_SWIFT})

    def test_count_blobs_counts_each_blob_under_its_own_name(self):
        def blob(text):
            return subprocess.run(["git", "-C", self.tmp.name, "hash-object", "-w", "--stdin"], input=text,
                                  capture_output=True, text=True, check=True).stdout.strip()
        rst = blob(fx.PAGE)
        script = blob("#!/bin/sh\necho a\n")
        fire = fx.cloc_count("fire.🔥", "#!/bin/sh\necho a\n")
        if "🔥" in cl.load_extension_table():                 # Mojo, in cloc 2.10
            self.assertEqual(fire[1], "Mojo")
        self.assertEqual(cl.count_blobs(self.tmp.name, [
            (rst, "docs/a.rst"),
            (rst, "docs/a.inc"),                      # the same content, split by another parser
            (script, "bin/run"),                      # no extension: cloc reads the shebang
            (script, "bin/run\nnext"),                # a newline cannot split the file list
            (rst, "back\\slash.rst"),                 # nor can cloc's unescaped JSON lose these
            (rst, "tab\there.rst"),
            (rst, 'q"uote.rst'),
            (rst, "trail.rst "),
            (script, "fire.🔥"),                      # an extension outside ASCII stays: Mojo
            (rst, "café.rst"),
            (blob("\x00\x01"), "data.bin"),          # binary: cloc counts nothing
            ("0" * 39 + "1", "gone.py"),              # not in the repository
        ]), [
            ({"code": 2, "comment": 2, "blank": 1}, "reStructuredText"),
            fx.cloc_count("a.inc", fx.PAGE),          # all code: BitBake to cloc 2.10
            ({"code": 2, "comment": 0, "blank": 0}, "Bourne Shell"),   # the shebang is code
            ({"code": 2, "comment": 0, "blank": 0}, "Bourne Shell"),
            ({"code": 2, "comment": 2, "blank": 1}, "reStructuredText"),
            ({"code": 2, "comment": 2, "blank": 1}, "reStructuredText"),
            ({"code": 2, "comment": 2, "blank": 1}, "reStructuredText"),
            (None, None),                             # "trail.rst_" has no extension cloc knows
            fire,
            ({"code": 2, "comment": 2, "blank": 1}, "reStructuredText"),
            (None, None),
            (None, None),
        ])

    def test_count_blobs_of_nothing_runs_nothing(self):
        self.assertEqual(cl.count_blobs("/nowhere", []), [])

    def test_require_cloc_passes(self):
        cl.require_cloc()


class TestRequireCloc(unittest.TestCase):
    """require_cloc against stand-in `cloc` scripts, each alone on PATH."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def path_with_cloc(self, script):
        # A directory per script: the version lookup is memoised by path.
        d = tempfile.mkdtemp(dir=self.tmp.name)
        with open(os.path.join(d, "cloc"), "w") as f:
            f.write("#!/bin/sh\n" + script + "\n")
        os.chmod(os.path.join(d, "cloc"), 0o755)
        return mock.patch.dict(os.environ, {"PATH": d})

    def test_a_missing_cloc_is_refused(self):
        with mock.patch.dict(os.environ, {"PATH": self.tmp.name}):
            with self.assertRaisesRegex(cl.ClocMissing, "not installed or not on PATH"):
                cl.require_cloc()

    def test_a_cloc_older_than_2_06_is_refused(self):
        for version in ("1.64", "1.98", "2.04", "2.05"):
            with self.subTest(version=version), self.path_with_cloc(f"echo {version}"):
                with self.assertRaises(cl.ClocMissing) as caught:
                    cl.require_cloc()
                self.assertIn(f"cloc {version} ", str(caught.exception))
                self.assertIn("2.06 or later", str(caught.exception))

    def test_cloc_2_06_and_later_is_accepted(self):
        # 10.00 sorts before 2.06 as a string; the comparison must be numeric.
        for version in ("2.06", "2.07", "2.10", "3.00", "10.00"):
            with self.subTest(version=version), self.path_with_cloc(f"echo {version}"):
                cl.require_cloc()

    def test_a_version_cloc_does_not_print_plainly_is_not_held_against_it(self):
        # A build that prints something else is let through; a cloc that
        # fails outright is reported by the first real run instead.
        for script in ("echo 'cloc development build'", "exit 2"):
            with self.subTest(script=script), self.path_with_cloc(script):
                cl.require_cloc()


def by_file(rows):
    """A `cloc --git --by-file --json <rev>` report: {path: language}."""
    report = {"header": {"cloc_version": "2.10", "n_files": len(rows)}}
    for path, language in rows.items():
        report[path] = {"blank": 0, "comment": 0, "code": 2, "language": language}
    report["SUM"] = {"blank": 0, "comment": 0, "code": 2 * len(rows), "nFiles": len(rows)}
    return report


BY_FILE = by_file({"App/Main.swift": "Swift", "MyApp/MyApp.xcprivacy": "XML",
                   "MyApp.xcodeproj/xcshareddata/xcschemes/MyApp.xcscheme": "XML", "README.md": "Markdown"})

BY_FILE_EXTENSIONLESS = by_file({"App/Main.swift": "Swift", "Makefile": "make", "scripts/go": "Bourne Shell",
                                 "go": "Python", ".envrc": "Bourne Shell",
                                 # cloc does not quote its CSV, which split a name like this one.
                                 "tools/de,ploy": "Bourne Shell"})


class TestLearnedExtensions(unittest.TestCase):
    def test_parse_by_file_json_maps_extension_to_language(self):
        learned = cl.parse_by_file_json(BY_FILE)
        self.assertEqual(learned, {"swift": "Swift", "xcprivacy": "XML", "xcscheme": "XML", "md": "Markdown"})

    def test_parse_by_file_json_keys_extensionless_files_by_path(self):
        # A file called "go" is a path entry, never an entry for ".go".
        learned = cl.parse_by_file_json(BY_FILE_EXTENSIONLESS)
        self.assertEqual(learned, {"swift": "Swift",
                                   cf.path_key("Makefile"): "make",
                                   cf.path_key("scripts/go"): "Bourne Shell",
                                   cf.path_key("go"): "Python",
                                   cf.path_key(".envrc"): "Bourne Shell",
                                   cf.path_key("tools/de,ploy"): "Bourne Shell"})

    def test_a_file_cloc_names_against_its_extension_is_learned_by_path(self):
        # Whichever order cloc lists the files in, .txt stays Text (the
        # extension table's language, which a file has) and CMakeLists.txt
        # gets an entry of its own.
        files = {"CMakeLists.txt": "CMake", "notes.txt": "Text", "a/b.txt": "Text"}
        for order in (list(files), list(reversed(files))):
            with self.subTest(first=order[0]):
                learned = cl.parse_by_file_json(by_file({p: files[p] for p in order}), {"txt": "Text"})
                self.assertEqual(learned, {"txt": "Text", cf.path_key("CMakeLists.txt"): "CMake"})

    def test_the_tables_language_wins_even_when_fewer_files_have_it(self):
        learned = cl.parse_by_file_json(by_file({"a.txt": "Text", "b.txt": "CMake", "c.txt": "CMake"}),
                                        {"txt": "Text"})
        self.assertEqual(learned, {"txt": "Text", cf.path_key("b.txt"): "CMake", cf.path_key("c.txt"): "CMake"})

    def test_an_extension_the_table_misnames_takes_its_files_majority(self):
        # .cgi is not in the table: two Perl scripts outvote one Python one,
        # which is learned by path. A tie goes to the language first in alphabetical order.
        learned = cl.parse_by_file_json(by_file({"a.cgi": "Perl", "odd.cgi": "Python", "b.cgi": "Perl"}), {})
        self.assertEqual(learned, {"cgi": "Perl", cf.path_key("odd.cgi"): "Python"})
        learned = cl.parse_by_file_json(by_file({"x.v": "Verilog-SystemVerilog", "y.v": "Coq"}),
                                        {"v": "Verilog-SystemVerilog/Coq"})
        self.assertEqual(learned, {"v": "Coq", cf.path_key("x.v"): "Verilog-SystemVerilog"})

    def test_a_path_key_is_the_path_behind_a_slash(self):
        self.assertEqual((cf.path_key("Makefile"), cf.path_key("scripts/go")), ("/Makefile", "/scripts/go"))

    def test_parse_by_file_json_skips_the_header_and_sum(self):
        self.assertEqual(cl.parse_by_file_json({"header": {"n_files": 0}, "SUM": {"code": 0, "nFiles": 0}}), {})

    def test_learned_paths_classify_diff_rows(self):
        table = cl.merge_language_tables(cf.parse_extension_table(EXT_TEXT),
                                         cl.parse_by_file_json(BY_FILE_EXTENSIONLESS))
        counts = {"code": 2, "comment": 1, "blank": 0}
        rows = {"added": {"Makefile": counts, "go": counts, "gone": counts},
                "removed": {"scripts/go": counts}}
        lines, _ = cl.classify_rows(rows, table, cf.DEFAULT_RULES)
        self.assertEqual(lines, {"make": [2, 0, 1, 0, 0, 0], "Python": [2, 0, 1, 0, 0, 0],
                                 "Bourne Shell": [0, 2, 0, 1, 0, 0], cf.OTHER: [2, 0, 1, 0, 0, 0]})

    def test_overlay_wins_over_show_ext(self):
        base = cf.parse_extension_table("swift  Swift\nm  MATLAB/Mathematica/Objective-C/MUMPS/Mercury\n")
        merged = cl.merge_language_tables(base, {"m": "Objective-C", "xcprivacy": "XML"})
        self.assertEqual(merged["m"], "Objective-C")
        self.assertEqual(merged["xcprivacy"], "XML")
        self.assertEqual(merged["swift"], "Swift")
        self.assertEqual(base["m"], "MATLAB/Mathematica/Objective-C/MUMPS/Mercury")   # input not mutated


@unittest.skipUnless(HAVE_CLOC, "cloc not installed")
class TestBuildLanguageTable(unittest.TestCase):
    def test_learns_from_head(self):
        with tempfile.TemporaryDirectory() as d:
            fx.make_repo(d)
            table = cl.build_language_table(d, "HEAD")
            self.assertEqual(table["swift"], "Swift")
            self.assertEqual(table["md"], "Markdown")
            self.assertIn("py", table)   # base show-ext entries are still present

    def commit_files(self, repo, files):
        for rel, text in files.items():
            os.makedirs(os.path.dirname(os.path.join(repo, rel)), exist_ok=True)
            with open(os.path.join(repo, rel), "w") as f:
                f.write(text)
        subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
        subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@t", "commit", "-qm", "more"], cwd=repo, check=True)

    def test_learns_a_name_with_a_comma_whole(self):
        with tempfile.TemporaryDirectory() as d:
            fx.make_extensionless_repo(d)
            self.commit_files(d, {"de,ploy": "#!/bin/sh\necho one\necho two\n"})
            learned = cl.learn_extensions(d, "HEAD")
            self.assertEqual(learned.get(cf.path_key("de,ploy")), "Bourne Shell")
            self.assertNotIn(cf.path_key("de"), learned)

    def test_learns_every_copy_of_a_duplicated_file(self):
        # cloc counts identical files once unless told otherwise; every path
        # still needs its language, because each copy has its own diff rows.
        with tempfile.TemporaryDirectory() as d:
            fx.make_extensionless_repo(d)
            script = "#!/bin/sh\necho same\n"
            self.commit_files(d, {"copy-a": script, "tools/copy-b": script})
            learned = cl.learn_extensions(d, "HEAD")
            self.assertEqual((learned.get("/copy-a"), learned.get("/tools/copy-b")), ("Bourne Shell", "Bourne Shell"))

    def test_learns_extensionless_paths_from_head(self):
        with tempfile.TemporaryDirectory() as d:
            fx.make_extensionless_repo(d)
            table = cl.build_language_table(d, "HEAD")
            for rel, (_, language) in fx.EXTENSIONLESS.items():
                with self.subTest(path=rel):
                    self.assertEqual(cf.language_for(rel, table), language)


if __name__ == "__main__":
    unittest.main()
