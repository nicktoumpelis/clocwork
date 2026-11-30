import copy
import json
import os
import re
import shutil
import subprocess
import tempfile
import types
import unittest
from unittest import mock

from clocwork import __version__
from clocwork import analyse as an
from clocwork import attribution as at
from clocwork import classify as cf
from clocwork import cloc as cl
from clocwork import config as cfg
from clocwork import paths
from clocwork import sources as src
from clocwork import tokens as tu
from clocwork import ui
from tests import repo_fixture as fx
from tests.ui_recorder import Recorder

HAVE_CLOC = shutil.which("cloc") is not None


class TestParseLog(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.hashes = fx.make_repo(cls.tmp.name)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_commits_in_history_order_with_parents(self):
        commits = an.parse_log(self.tmp.name, "main")
        self.assertEqual([c["hash"] for c in commits], self.hashes)
        self.assertEqual(commits[0]["parents"], [])
        self.assertEqual(commits[1]["parents"], [self.hashes[0]])
        self.assertEqual(commits[3]["parents"][0], self.hashes[1])   # merge's first parent is main
        self.assertEqual(len(commits[3]["parents"]), 2)

    def test_agent_and_message(self):
        commits = an.parse_log(self.tmp.name, "main")
        self.assertEqual(commits[1]["agent"], "Claude Opus 4.6")
        self.assertIsNone(commits[0]["agent"])
        self.assertEqual(commits[3]["message"], "Merge pull request #1 from x/feature")
        self.assertEqual(commits[0]["date"][:10], "2025-01-01")


class TestGitsOwnCount(unittest.TestCase):
    """git's count of a commit's lines, which cloc's is held against."""

    TABLE = {"swift": "Swift", "md": "Markdown", "/LICENSE": cf.UNCOUNTED}

    def test_parse_log_reads_a_rename_as_a_removal_and_an_addition(self):
        # With rename detection git gives one row, "old => new", that no
        # language can be read from.
        with tempfile.TemporaryDirectory() as d:
            fx.make_renamed_repo(d)
            rename = an.parse_log(d, "main")[1]
            self.assertEqual(sorted((n["file"], n["additions"], n["deletions"]) for n in rename["numstat"]),
                             [("middle", 3, 0), ("notes.md", 2, 0), ("notes.txt", 0, 2), ("old", 0, 3)])

    def test_parse_log_keeps_a_name_outside_ascii_as_it_is(self):
        with tempfile.TemporaryDirectory() as d:
            fx._git(d, "init", "-q", "-b", "main")
            fx._write(d, "caf\u00e9.md", fx.README)
            fx._git(d, "add", ".")
            fx._git(d, "commit", "-q", "-m", "one")
            self.assertEqual([n["file"] for n in an.parse_log(d, "main")[0]["numstat"]], ["caf\u00e9.md"])

    def test_parse_log_counts_the_root_commit_whatever_the_users_git_shows(self):
        # With log.showRoot off, git prints no numstat for a root commit.
        with tempfile.TemporaryDirectory() as d:
            fx.make_repo(d)
            fx._git(d, "config", "log.showRoot", "false")
            root = an.parse_log(d, "main")[0]
            self.assertEqual(sorted(n["file"] for n in root["numstat"]), ["App/main.swift", "README.md"])
            self.assertEqual(root["files"], 2)

    def test_parse_log_counts_a_file_git_gives_no_lines_for(self):
        # A binary file has no numstat row to sum, and is still a changed file.
        with tempfile.TemporaryDirectory() as d:
            fx._git(d, "init", "-q", "-b", "main")
            fx._write(d, "a.md", fx.README)
            with open(os.path.join(d, "blob.bin"), "wb") as f:
                f.write(bytes(range(256)) * 4)
            fx._git(d, "add", ".")
            fx._git(d, "commit", "-q", "-m", "one")
            commit = an.parse_log(d, "main")[0]
            self.assertEqual([n["file"] for n in commit["numstat"]], ["a.md"])
            self.assertEqual(commit["files"], 2)

    def test_net_lines_per_language(self):
        numstat = [{"file": "a.swift", "additions": 5, "deletions": 2}, {"file": "b/c.swift", "additions": 0, "deletions": 4},
                   {"file": "README.md", "additions": 3, "deletions": 0}]
        self.assertEqual(an.git_net(numstat, self.TABLE), {"Swift": -1, "Markdown": 3})

    def test_a_file_nothing_counts_and_one_of_no_known_language_are_left_out(self):
        # cloc counts neither, so git's lines for them have nothing to be held against.
        numstat = [{"file": "LICENSE", "additions": 20, "deletions": 0}, {"file": "data.xyz", "additions": 7, "deletions": 0},
                   {"file": "a.swift", "additions": 1, "deletions": 0}]
        self.assertEqual(an.git_net(numstat, self.TABLE), {"Swift": 1})
        self.assertEqual(an.git_net([], self.TABLE), {})

    def test_cloc_net_is_added_less_removed_over_every_line_type(self):
        self.assertEqual(an.cloc_net({"Swift": [3, 1, 2, 0, 1, 4], "Markdown": [0, 2, 0, 0, 0, 0]}), {"Swift": 1, "Markdown": -2})

    def test_count_gap_is_where_cloc_and_git_differ(self):
        lines = {"Swift": [3, 1, 2, 0, 1, 4], "Markdown": [5, 0, 0, 0, 0, 0]}
        self.assertEqual(an.count_gap(lines, {"Swift": 1, "Markdown": 5}), {})
        self.assertEqual(an.count_gap(lines, {"Swift": 1, "Markdown": 2}), {"Markdown": 3})
        self.assertEqual(an.count_gap(lines, {"Markdown": 5}), {"Swift": 1})                  # git saw no Swift
        self.assertEqual(an.count_gap({}, {"Swift": 4}), {"Swift": -4})                        # cloc saw none
        self.assertEqual(an.count_gap({cf.OTHER: [9, 0, 0, 0, 0, 0]}, {}), {})                 # Other is never held against git


@unittest.skipUnless(HAVE_CLOC, "cloc not installed")
class TestAnalyse(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.hashes = fx.make_repo(cls.tmp.name)
        cls.out = os.path.join(cls.tmp.name, "out.json")
        cls.cache = os.path.join(cls.tmp.name, "cache.json")
        cls.archive = os.path.join(cls.tmp.name, "token_usage.json")
        cls.data = an.analyse(cls.tmp.name, cls.out, cls.cache, cls.archive, report=ui.Reporter())

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_languages_ordered_by_code_at_head(self):
        self.assertEqual(self.data["languages"], ["Swift", "Markdown"])

    def test_per_commit_matrices(self):
        c = self.data["commits"]
        self.assertEqual(c[0]["lines"], {"Swift": fx.SWIFT_ROW_1, "Markdown": fx.MARKDOWN_ROW_1})
        self.assertEqual(c[0]["test_lines"], {})
        self.assertEqual(c[1]["lines"], {"Swift": fx.SWIFT_ROW_2})
        self.assertEqual(c[1]["test_lines"], {"Swift": fx.SWIFT_TEST_ROW_2})
        self.assertEqual(c[2]["lines"], {"Markdown": fx.MARKDOWN_ROW_3})
        self.assertEqual(c[3]["lines"], {})
        self.assertEqual([x["status"] for x in c], ["ok", "ok", "ok", "merge"])
        self.assertEqual(c[3]["agent"], "Misc")
        self.assertNotIn("swift_delta", c[0])

    def test_snapshot_and_reconciliation(self):
        s = self.data["summary"]
        self.assertEqual(s["head_snapshot"]["all"], {"Swift": fx.HEAD_SWIFT, "Markdown": fx.HEAD_MARKDOWN})
        self.assertEqual(s["head_snapshot"]["tests"], {"Swift": fx.HEAD_TEST_SWIFT})
        self.assertEqual(s["running_totals"]["all"], s["head_snapshot"]["all"])
        zero = {"code": 0, "comment": 0, "blank": 0}
        self.assertEqual(s["reconciliation"], {"Swift": zero, "Markdown": zero})
        self.assertEqual(s["mapping_check"], {"Swift": zero, "Markdown": zero})
        self.assertEqual(s["expected_drift"], {"Swift": 0, "Markdown": 0})
        self.assertEqual(s["unmeasured_commits"], 0)
        self.assertEqual(s["pending_commits"], 0)

    def test_counts_and_legacy_keys_removed(self):
        self.assertEqual(self.data["summary"]["misc_commits"], 1)
        self.assertEqual(self.data["summary"]["ai_assisted_commits"], 1)
        self.assertEqual(self.data["summary"]["human_only_commits"], 2)
        for key in ("daily", "biggest_gains", "biggest_drops", "agent_stats"):
            self.assertNotIn(key, self.data)
        self.assertEqual(self.data["first_appearances"]["Claude Opus 4.6"]["hash"], self.hashes[1][:7])
        with open(self.out) as f:
            self.assertEqual(json.load(f)["languages"], ["Swift", "Markdown"])

    def test_cache_is_written_and_reused(self):
        with open(self.cache) as f:
            cache = json.load(f)
        self.assertEqual(sorted(cache["commits"]), sorted(self.hashes[:3]))
        calls = []
        original = an.cl.diff_commit
        an.cl.diff_commit = lambda *a, **k: calls.append(a) or original(*a, **k)
        try:
            an.analyse(self.tmp.name, self.out, self.cache, self.archive, report=ui.Reporter())
        finally:
            an.cl.diff_commit = original
        self.assertEqual(calls, [])

    def test_cap_marks_pending(self):
        with tempfile.TemporaryDirectory() as d:
            hashes = fx.make_repo(d)
            data = an.analyse(d, os.path.join(d, "o.json"), os.path.join(d, "c.json"), os.path.join(d, "t.json"), max_commits=1, report=ui.Reporter())
            self.assertEqual([c["status"] for c in data["commits"]], ["ok", "pending", "pending", "merge"])
            self.assertEqual(data["summary"]["pending_commits"], 2)

    def test_jobs_reach_the_measuring_pass(self):
        seen = {}
        original = an.cl.measure_commits

        def spy(*a, **k):
            seen.update(k)
            return original(*a, **k)

        an.cl.measure_commits = spy
        try:
            an.analyse(self.tmp.name, self.out, self.cache, self.archive, jobs=3, report=ui.Reporter())
        finally:
            an.cl.measure_commits = original
        self.assertEqual(seen["jobs"], 3)

    def test_every_commit_carries_a_tokens_figure(self):
        # Zero when nothing is attributed, so the page can rely on the key.
        self.assertTrue(all(isinstance(c["tokens"], int) for c in self.data["commits"]))

    def test_every_commit_carries_a_token_kind(self):
        self.assertEqual({c["token_kind"] for c in self.data["commits"]}, {""})

    def test_a_commit_with_no_tokens_carries_zero_figures(self):
        figures = {(c["tokens"], c["token_kind"], c["tokens_tied"], c["cost_usd"]) for c in self.data["commits"]}
        self.assertEqual(figures, {(0, "", 0, 0.0)})

    def test_commit_records_have_the_dashboard_fixtures_keys(self):
        from tests.test_fixture_shape import fixture
        self.assertEqual(set(fixture.build()["commits"][0]), set(self.data["commits"][0]))

    def test_summary_names_the_build_that_analysed(self):
        self.assertEqual(self.data["summary"]["analysed_by"]["version"], __version__)
        self.assertIn("commit", self.data["summary"]["analysed_by"])
        from tests.test_fixture_shape import fixture
        self.assertEqual(set(fixture.build()["summary"]["analysed_by"]), set(self.data["summary"]["analysed_by"]))

    def test_summary_carries_a_tokens_block(self):
        t = self.data["summary"]["tokens"]
        self.assertEqual(t["measured_total"], 0)      # no transcripts for the fixture repo
        self.assertEqual(t["per_day"], [])
        self.assertEqual(t["sources"], [])
        # The fixture repository has one Claude commit and no logs on this machine.
        self.assertEqual((t["unmeasured_agent_commits"], t["unmeasured_agents"]), (1, ["Claude Code"]))


@unittest.skipUnless(HAVE_CLOC, "cloc not installed")
class TestTiesOnRun(unittest.TestCase):
    """analyse() meets the archive's ties with the history it reads from git: by a commit's full hash, and by its
    author time for a hash the history does not hold."""

    def test_a_tie_meets_a_commit_by_its_hash_and_a_rewritten_one_by_its_author_time(self):
        with tempfile.TemporaryDirectory() as d:
            repo = os.path.join(d, "MyApp")
            os.makedirs(repo)
            fx.make_repo(repo)
            log = subprocess.run(["git", "log", "--all", "--format=%H %at %s"], cwd=repo, check=True,
                                 capture_output=True, text=True).stdout.splitlines()
            made = {subject: (full, int(at)) for full, at, subject in (line.split(" ", 2) for line in log)}
            notes = made["Notes"][0]                        # a commit with no trailer, met by its hash
            initial_at = made["Initial"][1]                 # met by its author time, under a hash git never made
            # The Claude Opus 4.6 commit's day, 2025-01-02: 600 Opus 4.6 tokens, of which 300 are tied to the Notes
            # commit and 200 to a rewritten commit made at the Initial commit's author time. The 100 left go to the
            # "Add tests" commit, the day's one commit crediting the model. $5 a million.
            days = {}
            tu.record(days, "2025-01-02", "claude-opus-4-6",
                      {"input": 600, "output": 0, "cache_read": 0, "cache_write": 0}, effort="high")
            for tied, when, n in ((notes, None, 300), ("f" * 40, initial_at, 200)):
                tu.record_commit(days, "2025-01-02", tied, when, "claude-opus-4-6",
                                 {"input": n, "output": 0, "cache_read": 0, "cache_write": 0}, effort="high")
            archive = os.path.join(d, "token_usage.json")
            tu.save(archive, {date: {"claude-code": record} for date, record in days.items()})
            out = os.path.join(d, "out.json")
            an.analyse(repo, out, os.path.join(d, "cache.json"), archive, report=ui.Reporter())
            with open(out) as f:
                written = json.load(f)
        by_hash = {c["full_hash"]: c for c in written["commits"]}
        figures = {subject: tuple(by_hash[full][k] for k in ("tokens", "tokens_tied", "cost_usd"))
                   for subject, (full, _) in made.items()}
        self.assertEqual(figures, {"Initial": (200, 200, 0.001), "Add tests": (100, 0, 0.0005),
                                   "Notes": (300, 300, 0.0015), "Merge pull request #1 from x/feature": (0, 0, 0.0)})
        tokens = written["summary"]["tokens"]
        self.assertEqual((tokens["tied_commits"], tokens["tied_tokens"], tokens["measured_total"]), (2, 500, 600))


@unittest.skipUnless(HAVE_CLOC, "cloc not installed")
class TestNonPrMerge(unittest.TestCase):
    def test_multi_parent_commit_is_a_merge(self):
        with tempfile.TemporaryDirectory() as d:
            fx.make_repo(d)
            extra, merge = fx.add_branch_merge(d)
            data = an.analyse(d, os.path.join(d, "o.json"), os.path.join(d, "c.json"), os.path.join(d, "t.json"), report=ui.Reporter())
            by_hash = {c["full_hash"]: c for c in data["commits"]}
            self.assertEqual(by_hash[extra]["lines"], {"Markdown": [1, 0, 0, 0, 0, 0]})
            self.assertEqual(by_hash[merge]["status"], "merge")
            self.assertEqual(by_hash[merge]["agent"], "Misc")
            self.assertEqual(by_hash[merge]["lines"], {})
            zero = {"code": 0, "comment": 0, "blank": 0}
            self.assertEqual(data["summary"]["reconciliation"]["Markdown"], zero)   # no double counting
            self.assertEqual(data["summary"]["misc_commits"], 2)


@unittest.skipUnless(HAVE_CLOC, "cloc not installed")
class TestInputs(unittest.TestCase):
    def test_not_a_repository(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(paths.NotARepository):
                an.analyse(d, os.path.join(d, "o.json"), os.path.join(d, "c.json"), os.path.join(d, "t.json"), report=ui.Reporter())

    def test_empty_repository_is_an_error_not_an_empty_dashboard(self):
        with tempfile.TemporaryDirectory() as d:
            subprocess.run(["git", "init", "-q"], cwd=d, check=True)
            with self.assertRaises(an.NoCommits):
                an.analyse(d, os.path.join(d, "o.json"), os.path.join(d, "c.json"), os.path.join(d, "t.json"), report=ui.Reporter())

    def test_configured_rules_change_the_test_split(self):
        with tempfile.TemporaryDirectory() as d:
            fx.make_repo(d)
            conf = cfg.parse('[tests]\ninclude = ["App/**"]\n', "x")
            data = an.analyse(d, os.path.join(d, "o.json"), os.path.join(d, "c.json"), os.path.join(d, "t.json"),
                              config=conf, report=ui.Reporter())
            self.assertEqual(data["commits"][0]["test_lines"], {"Swift": fx.SWIFT_ROW_1})
            self.assertEqual(data["summary"]["head_snapshot"]["tests"]["Swift"], fx.HEAD_SWIFT)

    def test_extensionless_files_count_as_cloc_names_them_in_every_commit(self):
        with tempfile.TemporaryDirectory() as d:
            fx.make_extensionless_repo(d)
            data = an.analyse(d, os.path.join(d, "o.json"), os.path.join(d, "c.json"), os.path.join(d, "t.json"),
                              report=ui.Reporter())
            self.assertEqual(data["commits"][0]["lines"],
                             {lang: [2, 0, 0, 0, 0, 0] for _, lang in fx.EXTENSIONLESS.values()})
            self.assertEqual(data["commits"][1]["lines"], {"Bourne Shell": [1, 0, 0, 0, 0, 0]})
            s = data["summary"]
            self.assertEqual(s["head_snapshot"]["all"]["Bourne Shell"], {"code": 3, "comment": 0, "blank": 0})
            zero = {"code": 0, "comment": 0, "blank": 0}
            self.assertEqual(set(s["mapping_check"]), {lang for _, lang in fx.EXTENSIONLESS.values()})
            self.assertEqual(s["mapping_check"], {lang: zero for lang in s["mapping_check"]})
            self.assertEqual(s["reconciliation"], {lang: zero for lang in s["mapping_check"]})

    def run_quietly(self, d):
        return an.analyse(d, os.path.join(d, "o.json"), os.path.join(d, "c.json"), os.path.join(d, "t.json"),
                          report=ui.Reporter())

    def assert_no_drift(self, summary):
        for name in ("reconciliation", "mapping_check"):
            with self.subTest(check=name):
                self.assertEqual({l: v for l, v in summary[name].items() if any(v.values())}, {})

    def test_path_history_reads_renames_newest_first_whatever_the_names(self):
        with tempfile.TemporaryDirectory() as d:
            hashes = fx.make_renamed_repo(d)
            fx._git(d, "mv", "notes.md", "my notes, v2.md")
            fx._git(d, "commit", "-q", "-m", "Rename again", date="2025-01-04T10:00:00+00:00")
            hashes.append(fx._git(d, "rev-parse", "HEAD").strip())
            renamed, symlinks = an.path_history(d, "main")
            self.assertEqual([(r.commit, r.old, r.new) for r in renamed],
                             [(hashes[3], "notes.md", "my notes, v2.md"), (hashes[2], "middle", "bin/final"),
                              (hashes[1], "old", "middle"), (hashes[1], "notes.txt", "notes.md")])
            self.assertEqual(symlinks, set())
            # Each side's blob, as the commit and its parent hold it.
            final = renamed[1]
            self.assertEqual(final.old_blob, fx._git(d, "rev-parse", f"{hashes[1]}:middle").strip())
            self.assertEqual(final.new_blob, fx._git(d, "rev-parse", f"{hashes[2]}:bin/final").strip())
            self.assertEqual(an.path_history(d, "main~3"), ([], set()))

    def test_path_history_names_every_path_that_was_a_symlink(self):
        # A renamed symlink is not a renamed file: it has no lines to move.
        with tempfile.TemporaryDirectory() as d:
            fx.make_symlink_repo(d)
            fx._git(d, "mv", "LINK.md", "a link.md")
            fx._git(d, "commit", "-q", "-m", "Rename the link", date="2025-01-02T10:00:00+00:00")
            renamed, symlinks = an.path_history(d, "main")
            self.assertEqual(renamed, [])
            self.assertEqual(symlinks, {"LINK.md", "a link.md", "lib"})

    def test_a_renamed_file_moves_its_lines_to_the_language_of_its_new_name(self):
        # cloc reports a rename under the old name. A script renamed twice
        # (old -> middle -> bin/final) stays Bourne Shell throughout, with no
        # Other row; the text file that became Markdown leaves Text at the
        # rename and arrives in Markdown.
        with tempfile.TemporaryDirectory() as d:
            fx.make_renamed_repo(d)
            data = self.run_quietly(d)
            self.assertEqual(data["commits"][0]["lines"], {"Bourne Shell": [3, 0, 0, 0, 0, 0],
                                                           "Text": [2, 0, 0, 0, 0, 0]})
            self.assertEqual(data["commits"][1]["lines"], {"Markdown": [2, 0, 0, 0, 0, 0],
                                                           "Text": [0, 2, 0, 0, 0, 0]})
            self.assertEqual(data["commits"][2]["lines"], {"Bourne Shell": [1, 0, 0, 0, 0, 0]})
            self.assertNotIn(cf.OTHER, data["summary"]["head_snapshot"]["all"])
            self.assertNotIn(cf.OTHER, data["languages"])
            self.assert_no_drift(data["summary"])

    def test_a_rename_that_changes_language_leaves_no_drift_in_any_line_type(self):
        # The page's two comment lines count as comments under .rst and as
        # code under .inc; the Python file was counted by nobody before. The
        # page, gone at HEAD, is named as cloc named its content (BitBake to
        # cloc 2.10), not by the extension table's ambiguous name.
        with tempfile.TemporaryDirectory() as d:
            fx.make_language_change_repo(d)
            data = self.run_quietly(d)
            inc = fx.cloc_count("contents.inc", fx.PAGE)[1]
            self.assertNotIn(inc, (None, cl.load_extension_table()["inc"]))
            self.assertEqual(data["commits"][1]["lines"], {inc: [4, 0, 0, 0, 1, 0],
                                                           "Python": [3, 0, 0, 0, 0, 0],
                                                           "reStructuredText": [0, 2, 0, 2, 0, 1]})
            self.assertEqual(data["commits"][2]["lines"], {inc: [0, 4, 0, 0, 0, 1]})
            s = data["summary"]
            self.assertEqual({l: v["code"] for l, v in s["head_snapshot"]["all"].items()},
                             {"Markdown": 1, "Python": 3})
            self.assert_no_drift(s)

    def test_a_file_cloc_names_against_its_extension_keeps_that_name_in_every_commit(self):
        # Whichever order cloc lists them in, CMakeLists.txt is CMake and
        # notes.txt Text; the odd Python .cgi does not relabel the Perl ones.
        for order in (list(fx.NAMED_AGAINST_EXTENSION), list(reversed(fx.NAMED_AGAINST_EXTENSION))):
            with self.subTest(order=order[0]), tempfile.TemporaryDirectory() as d:
                fx.make_named_against_extension_repo(d, order)
                data = self.run_quietly(d)
                for commit, rel in zip(data["commits"], order):
                    self.assertEqual(commit["lines"], {fx.NAMED_AGAINST_EXTENSION[rel][1]: [2, 0, 0, 0, 0, 0]}, rel)
                self.assert_no_drift(data["summary"])

    def test_a_failed_count_of_the_renamed_files_is_a_warning(self):
        with tempfile.TemporaryDirectory() as d:
            fx.make_language_change_repo(d)
            rec = Recorder()
            with mock.patch.object(an.cl, "count_blobs", side_effect=an.cl.ClocError("bad JSON")):
                data = an.analyse(d, os.path.join(d, "o.json"), os.path.join(d, "c.json"),
                                  os.path.join(d, "t.json"), report=rec)
            self.assertIn("could not count the renamed files (bad JSON); "
                          "renames that change language will drift", rec.of("warn"))
            self.assertEqual(data["commits"][1]["status"], "ok")
            drifting = [l for l, v in data["summary"]["reconciliation"].items() if any(v.values())]
            self.assertTrue(drifting)
            # Drift no merge accounts for is shown by default, not only in -v's table.
            # Python is short of lines. The page's language (cloc's name for
            # .inc varies with its version) has as many lines as the
            # snapshot, some under another line type: git's count does not
            # tell the types apart, so that is no warning.
            totals = {l: sum(v.values()) for l, v in data["summary"]["reconciliation"].items() if any(v.values())}
            self.assertEqual(sorted(totals), sorted(drifting))
            self.assertIn(totals["Python"], (-2, -3))                    # -3 with cloc 2.06, -2 with later ones
            self.assertEqual([lines for lang, lines in totals.items() if lang != "Python"], [0])
            self.assertIn("running totals drift from main's snapshot in 1 language beyond what its merges account for "
                          "(-v shows the table)", rec.of("warn"))
            # The commits to look at, the first among them: git counts the
            # lines of the file that became Python there, under the name cloc
            # does not count. Between them they hold all of the drift.
            (named,) = [value for label, value in rec.of("detail") if label == "cloc vs git"]
            gaps = {short: int(lines) for short, lines in re.findall(r"(\w{7}) Python ([+-]\d+)", named)}
            self.assertIn(data["commits"][0]["hash"], gaps)
            self.assertEqual(sum(gaps.values()), totals["Python"])
            # The table's guess: the page's old name takes the table's
            # language for its new name.
            self.assertEqual(data["commits"][0]["lines"],
                             {"Markdown": [1, 0, 0, 0, 0, 0], cl.load_extension_table()["inc"]: [2, 0, 2, 0, 1, 0]})

    def test_a_failed_count_still_resolves_a_chain_of_renames(self):
        with tempfile.TemporaryDirectory() as d:
            fx._git(d, "init", "-q", "-b", "main")
            fx._write(d, "a.txt", "one\ntwo\nthree\nfour\n")
            fx._git(d, "add", ".")
            fx._git(d, "commit", "-q", "-m", "Add", date="2025-01-01T10:00:00+00:00")
            for old, new, day in (("a.txt", "b.rst", 2), ("b.rst", "c.md", 3)):
                fx._git(d, "mv", old, new)
                fx._git(d, "commit", "-q", "-m", "Move", date=f"2025-01-0{day}T10:00:00+00:00")
            with mock.patch.object(an.cl, "count_blobs", side_effect=OSError("no room")):
                s = self.run_quietly(d)["summary"]
            self.assert_no_drift(s)

    def test_a_name_renamed_away_and_created_again_keeps_its_own_language(self):
        # notes.txt's four lines leave Text at the rename, so the new
        # notes.txt is the only Text left.
        with tempfile.TemporaryDirectory() as d:
            fx.make_recreated_name_repo(d)
            s = self.run_quietly(d)["summary"]
            self.assertEqual({l: v["code"] for l, v in s["head_snapshot"]["all"].items()},
                             {"Markdown": 4, "Text": 2})
            self.assert_no_drift(s)

    def test_a_symlink_is_counted_neither_in_the_history_nor_at_head(self):
        # cloc counts a symlink added with its target in the diff, but not one
        # added later, nor the target's later edits through it.
        with tempfile.TemporaryDirectory() as d:
            fx.make_symlink_repo(d)
            os.symlink("src/app.py", os.path.join(d, "app.py"))
            fx._write(d, "AGENTS.md", "# Agents\n\nRead this.\nAnd this.\n")
            fx._git(d, "add", ".")
            fx._git(d, "commit", "-q", "-m", "Another link", date="2025-01-02T10:00:00+00:00")
            data = self.run_quietly(d)
            self.assertEqual(data["commits"][0]["lines"], {"Markdown": [2, 0, 0, 0, 1, 0], "Python": [1, 0, 0, 0, 0, 0]})
            s = data["summary"]
            self.assertEqual({l: v["code"] for l, v in s["head_snapshot"]["all"].items()}, {"Markdown": 3, "Python": 1})
            self.assert_no_drift(s)

    def test_identical_files_count_once_each_at_head_as_in_the_history(self):
        with tempfile.TemporaryDirectory() as d:
            fx.make_identical_files_repo(d)
            s = self.run_quietly(d)["summary"]
            self.assertEqual(s["head_snapshot"]["all"]["Python"]["code"], 4)
            self.assertEqual(s["head_snapshot"]["all"]["Bourne Shell"]["code"], 4)
            self.assert_no_drift(s)

    def test_claude_code_tokens_land_only_on_claude_commits_and_the_rest_are_named(self):
        # The polyglot fixture credits Copilot, Cursor and Claude Opus 4.6 on
        # three days; the archive holds Claude Code's record for Claude's day.
        with tempfile.TemporaryDirectory() as d:
            fx.make_polyglot_repo(d)
            archive = os.path.join(d, "t.json")
            with open(archive, "w") as f:
                json.dump({"version": 3, "days": {"2025-02-03": {"claude-code": {"turns": 1, "models": {
                    "claude-opus-4-6": {"unrecorded": {
                        "turns": 1, "input": 0, "output": 70, "cache_read": 0, "cache_write": 0}}}}}}}, f)
            rec = Recorder()
            data = an.analyse(d, os.path.join(d, "o.json"), os.path.join(d, "c.json"), archive, report=rec)
            tokens = {c["agent"]: c["tokens"] for c in data["commits"] if c["agent"]}
            kinds = {c["agent"]: c["token_kind"] for c in data["commits"] if c["agent"]}
            self.assertEqual((kinds["Claude Opus 4.6"], kinds["Copilot"], kinds["Cursor"]), ("m", "", ""))
            self.assertEqual((tokens["Claude Opus 4.6"], tokens["Copilot"], tokens["Cursor"]), (70, 0, 0))
            by_agent = {c["agent"]: c for c in data["commits"] if c["agent"]}
            # 70 output of Opus 4.6 at $25 a million; nothing is tied, and a commit without tokens costs nothing.
            self.assertEqual(by_agent["Claude Opus 4.6"]["tokens_tied"], 0)
            self.assertAlmostEqual(by_agent["Claude Opus 4.6"]["cost_usd"], 0.00175, places=4)
            self.assertEqual((by_agent["Copilot"]["tokens_tied"], by_agent["Copilot"]["cost_usd"]), (0, 0.0))
            self.assertTrue(any("2 AI commits get no share of a day and no estimate (Copilot CLI, Cursor): "
                                "no token logs from their agent cover their work" in r.plain for r in rec.rows), rec.rows)

    def test_configured_agents_are_used(self):
        # The polyglot fixture's last commit credits "Jules", which no built-in
        # rule knows: unattributed by default, attributed once config names it.
        with tempfile.TemporaryDirectory() as d:
            fx.make_polyglot_repo(d)
            args = (d, os.path.join(d, "o.json"), os.path.join(d, "c.json"), os.path.join(d, "t.json"))
            plain = an.analyse(*args, report=ui.Reporter())
            self.assertIsNone(plain["commits"][3]["agent"])
            conf = cfg.parse('[agents]\nextra = [{ match = "Jules", name = "Jules" }]\n', "x")
            data = an.analyse(*args, config=conf, report=ui.Reporter())
            self.assertEqual(data["commits"][3]["agent"], "Jules")
            self.assertIn("Jules", data["first_appearances"])

    def test_branch_snapshot_and_test_share_follow_the_requested_ref(self):
        # A `docs` branch, not merged, adds a Python test file; main stays
        # checked out with an untracked docs/ directory of the same name, which
        # cloc would take for the ref if it were given the bare branch name.
        with tempfile.TemporaryDirectory() as d:
            fx.make_repo(d)
            fx._git(d, "checkout", "-q", "-b", "docs")
            fx._write(d, "tests/test_x.py", "def test_x():\n    assert True\n")
            fx._git(d, "add", ".")
            fx._git(d, "commit", "-q", "-m", "Python test", date="2025-01-07T10:00:00+00:00")
            fx._git(d, "checkout", "-q", "main")
            fx._write(d, "docs/decoy.md", "# decoy\n")
            fx._write(d, "main/decoy.md", "# decoy\n")
            args = (d, os.path.join(d, "o.json"), os.path.join(d, "c.json"), os.path.join(d, "t.json"))
            rec = Recorder()
            on_docs = an.analyse(*args, branch="docs", report=rec)
            self.assertEqual(on_docs["summary"]["total_commits"], 5)
            self.assertEqual(on_docs["summary"]["head_snapshot"]["tests"]["Python"]["code"], 2)
            self.assertEqual({l: v for l, v in on_docs["summary"]["reconciliation"].items() if any(v.values())}, {})
            self.assertTrue(any(r.plain.startswith("Test code at docs:") for r in rec.rows), rec.rows)
            on_main = an.analyse(*args, report=ui.Reporter())
            self.assertEqual(on_main["summary"]["total_commits"], 4)
            self.assertNotIn("Python", on_main["summary"]["head_snapshot"]["all"])
            self.assertEqual(on_main["summary"]["head_snapshot"]["all"]["Swift"], fx.HEAD_SWIFT)

    def test_shallow_clone_is_warned_about(self):
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "src")
            os.makedirs(src)
            fx.make_repo(src)
            shallow = os.path.join(d, "shallow")
            subprocess.run(["git", "clone", "-q", "--depth", "1", "file://" + src, shallow], check=True, capture_output=True)
            rec = Recorder()
            an.analyse(shallow, os.path.join(d, "o.json"), os.path.join(d, "c.json"), os.path.join(d, "t.json"), report=rec)
            self.assertTrue(any("shallow" in w for w in rec.of("warn")), rec.events)

    def test_explicit_branch(self):
        with tempfile.TemporaryDirectory() as d:
            fx.make_repo(d)
            data = an.analyse(d, os.path.join(d, "o.json"), os.path.join(d, "c.json"), os.path.join(d, "t.json"),
                              branch="feature", report=ui.Reporter())
            self.assertEqual(data["summary"]["total_commits"], 3)

    def test_the_phase_result_and_the_summary(self):
        with tempfile.TemporaryDirectory() as d:
            fx.make_repo(d)
            rec = Recorder()
            data = an.analyse(d, os.path.join(d, "o.json"), os.path.join(d, "c.json"), os.path.join(d, "t.json"),
                              report=rec)
            (text, more), = rec.of("done")
            total = data["summary"]["total_commits"]
            merges = sum(1 for c in data["commits"] if c["is_merge"])
            self.assertTrue(text.startswith(f"{total:,} commits on main @ "), text)
            self.assertEqual(more, (f"{total - merges:,} measured, 0 from cache",))
            # A long history is read before anything is measured: the live line says so.
            self.assertEqual(rec.of("status"), ["reading the history of main",
                                                f"measuring {total - merges:,} new commits with cloc, 1 at a time",
                                                "blaming 4 files at main, 1 at a time"])
            blame = [v for k, v in rec.of("detail") if k == "blame"]
            self.assertRegex(blame[0], r"^4 files, 4 blamed afresh, 0 from cache, \d[\d.]*(s|m\d\ds|h\d\dm)$")
            # Every line at main credited: the Claude commit's, the merge's member's, the rest human.
            at_head = data["summary"]["lines_at_head"]
            self.assertEqual(set(at_head), {"total", "human", "by_agent", "unattributed"})
            self.assertEqual(at_head["by_agent"], {"Claude Opus 4.6": at_head["by_agent"]["Claude Opus 4.6"]})
            self.assertGreater(at_head["by_agent"]["Claude Opus 4.6"], 0)
            self.assertEqual(at_head["total"], at_head["human"] + at_head["by_agent"]["Claude Opus 4.6"])
            self.assertEqual(at_head["unattributed"], 0)
            # The merge is pull request 1 and so is the Notes commit it brought in.
            self.assertEqual([c["pr"] for c in data["commits"]], [None, None, 1, 1])
            self.assertEqual([r.label for r in rec.rows][:3], ["Commits", "Tokens", "Tests"])
            title, header, rows = rec.lines
            self.assertEqual((title, header), ("Lines at main", ("", "code", "comment", "blank", "drift", "unexplained")))
            self.assertEqual({r[5] for r in rows}, {"+0"})
            self.assertEqual({r[0] for r in rows}, set(data["languages"]))
            # A second run measures nothing new.
            rec = Recorder()
            an.analyse(d, os.path.join(d, "o.json"), os.path.join(d, "c.json"), os.path.join(d, "t.json"), report=rec)
            self.assertEqual(rec.of("done")[0][1], (f"0 measured, {total - merges:,} from cache",))
            self.assertEqual(rec.of("status"), ["reading the history of main"])
            blame = [v for k, v in rec.of("detail") if k == "blame"]
            self.assertRegex(blame[0], r"^4 files, 0 blamed afresh, 4 from cache, \d[\d.]*(s|m\d\ds|h\d\dm)$")
            self.assertFalse([w for w in rec.of("warn") if "drift" in w], rec.of("warn"))

    def make_merge_with_a_line_of_its_own(self, d):
        """Five lines on main, one more at each end from the two branches, and
        a merge that adds a line no commit holds."""
        fx._git(d, "init", "-q", "-b", "main")
        fx._write(d, "notes.md", "b\nc\nd\ne\nf\n")
        fx._git(d, "add", ".")
        fx._git(d, "commit", "-q", "-m", "Notes", date="2025-01-01T10:00:00+00:00")
        fx._git(d, "checkout", "-q", "-b", "feature")
        fx._write(d, "notes.md", "b\nc\nd\ne\nf\ng\n")
        fx._git(d, "commit", "-q", "-am", "An end", date="2025-01-02T10:00:00+00:00")
        fx._git(d, "checkout", "-q", "main")
        fx._write(d, "notes.md", "a\nb\nc\nd\ne\nf\n")
        fx._git(d, "commit", "-q", "-am", "A start", date="2025-01-03T10:00:00+00:00")
        fx._git(d, "merge", "-q", "--no-ff", "--no-commit", "feature")
        fx._write(d, "notes.md", "a\nb\nc\nd\ne\nf\ng\nh\n")
        fx._git(d, "commit", "-q", "-am", "Merge branch 'feature'", date="2025-01-04T10:00:00+00:00")

    def test_drift_a_merge_accounts_for_is_no_warning(self):
        with tempfile.TemporaryDirectory() as d:
            self.make_merge_with_a_line_of_its_own(d)
            rec = Recorder()
            data = an.analyse(d, os.path.join(d, "o.json"), os.path.join(d, "c.json"), os.path.join(d, "t.json"), report=rec)
            s = data["summary"]
            self.assertEqual(s["head_snapshot"]["all"], {"Markdown": {"code": 8, "comment": 0, "blank": 0}})
            # The three commits hold seven of the eight lines: the merge's own is in no commit.
            self.assertEqual(s["reconciliation"], {"Markdown": {"code": -1, "comment": 0, "blank": 0}})
            self.assertEqual(s["expected_drift"], {"Markdown": -1})
            self.assertEqual(rec.of("warn"), [])
            title, header, rows = rec.lines
            self.assertEqual(rows, [("Markdown", "8", "0", "0", "-1 / +0 / +0", "+0")])
            self.assertFalse([label for label, _ in rec.of("detail") if label == "cloc vs git"])

    def miscounting(self, commit, path, extra):
        """cl.diff_commit, but with `extra` more code lines added to `path` in one commit."""
        real = an.cl.diff_commit

        def differ(repo, parent, this):
            rows = real(repo, parent, this)
            if this == commit:
                rows["added"][path]["code"] += extra
            return rows
        return mock.patch.object(an.cl, "diff_commit", side_effect=differ)

    def test_drift_no_merge_accounts_for_is_a_warning_that_names_the_commit(self):
        with tempfile.TemporaryDirectory() as d:
            hashes = fx.make_repo(d)
            rec = Recorder()
            with self.miscounting(hashes[1], "App/main.swift", 10):
                data = an.analyse(d, os.path.join(d, "o.json"), os.path.join(d, "c.json"), os.path.join(d, "t.json"), report=rec)
            s = data["summary"]
            self.assertEqual(s["reconciliation"]["Swift"], {"code": 10, "comment": 0, "blank": 0})
            self.assertEqual(s["expected_drift"], {"Swift": 0, "Markdown": 0})
            self.assertEqual(rec.of("warn"), ["running totals drift from main's snapshot in 1 language beyond what its merges "
                                              "account for (-v shows the table)"])
            self.assertIn(("cloc vs git", f"{hashes[1][:7]} Swift +10"), rec.of("detail"))
            title, header, rows = rec.lines
            self.assertEqual({r[0]: r[5] for r in rows}, {"Swift": "+10", "Markdown": "+0"})

    def test_the_five_largest_differences_are_named_and_the_rest_counted(self):
        with tempfile.TemporaryDirectory() as d:
            fx._git(d, "init", "-q", "-b", "main")
            hashes = []
            for i in range(7):
                fx._write(d, f"n{i}.md", "one\ntwo\n")
                fx._git(d, "add", ".")
                fx._git(d, "commit", "-q", "-m", f"Note {i}", date=f"2025-01-0{i + 1}T10:00:00+00:00")
                hashes.append(fx._git(d, "rev-parse", "HEAD"))
            extras = [3, 9, 1, 7, 5, 2, 8]                                   # by commit, in history order
            real = an.cl.diff_commit

            def differ(repo, parent, this):
                rows = real(repo, parent, this)
                i = hashes.index(this)
                rows["added"][f"n{i}.md"]["code"] += extras[i]
                return rows
            rec = Recorder()
            with mock.patch.object(an.cl, "diff_commit", side_effect=differ):
                an.analyse(d, os.path.join(d, "o.json"), os.path.join(d, "c.json"), os.path.join(d, "t.json"), report=rec)
            largest = sorted(range(7), key=lambda i: -extras[i])[:5]
            self.assertEqual([value for label, value in rec.of("detail") if label == "cloc vs git"],
                             ["; ".join(f"{hashes[i][:7]} Markdown +{extras[i]}" for i in largest) + "; and 2 more"])

    def gone_script(self, d):
        """A script cloc knows by its first line, added and then removed: at
        main no name of its kind is left to learn, so its lines are Other."""
        fx._git(d, "init", "-q", "-b", "main")
        fx._write(d, "notes.md", "one\n")
        fx._write(d, "tool", "#!/bin/sh\necho a\necho b\n")
        fx._git(d, "add", ".")
        fx._git(d, "commit", "-q", "-m", "A tool", date="2025-01-01T10:00:00+00:00")
        first = fx._git(d, "rev-parse", "HEAD")
        fx._git(d, "rm", "-q", "tool")
        fx._git(d, "commit", "-q", "-m", "Drop it", date="2025-01-02T10:00:00+00:00")
        return first

    def test_other_is_not_held_against_git_and_says_so(self):
        # git counts every file of no known language, cloc only some, so
        # there is no count to explain Other's drift by. It is warned of as
        # before, any drift, in words that do not claim merges were ruled out.
        with tempfile.TemporaryDirectory() as d:
            first = self.gone_script(d)
            rec = Recorder()
            data = an.analyse(d, os.path.join(d, "o.json"), os.path.join(d, "c.json"), os.path.join(d, "t.json"), report=rec)
            self.assertEqual(data["commits"][0]["lines"][cf.OTHER], [3, 0, 0, 0, 0, 0])
            self.assertNotIn(cf.OTHER, data["summary"]["expected_drift"])
            self.assertEqual(rec.of("warn"), [])
            self.assertEqual({r[0]: r[5] for r in rec.lines[2]}, {"Markdown": "+0", cf.OTHER: "n/a"})
            rec = Recorder()
            with self.miscounting(first, "tool", 3):
                data = an.analyse(d, os.path.join(d, "o2.json"), os.path.join(d, "c2.json"), os.path.join(d, "t.json"), report=rec)
            self.assertEqual(data["summary"]["reconciliation"][cf.OTHER], {"code": 3, "comment": 0, "blank": 0})
            self.assertEqual(rec.of("warn"), ["running totals of files in no known language drift from main's snapshot; "
                                              "they are not held against git's count (-v shows the table)"])
            self.assertEqual({r[0]: r[5] for r in rec.lines[2]}, {"Markdown": "+0", cf.OTHER: "n/a"})
            self.assertFalse([label for label, _ in rec.of("detail") if label == "cloc vs git"])

    def test_a_merge_and_a_miscount_together_warn_only_of_the_miscount(self):
        with tempfile.TemporaryDirectory() as d:
            self.make_merge_with_a_line_of_its_own(d)
            first = fx._git(d, "rev-list", "--max-parents=0", "main")
            rec = Recorder()
            with self.miscounting(first, "notes.md", 4):
                data = an.analyse(d, os.path.join(d, "o.json"), os.path.join(d, "c.json"), os.path.join(d, "t.json"), report=rec)
            self.assertEqual(data["summary"]["reconciliation"], {"Markdown": {"code": 3, "comment": 0, "blank": 0}})
            self.assertEqual(data["summary"]["expected_drift"], {"Markdown": -1})
            self.assertEqual(len(rec.of("warn")), 1)
            self.assertEqual(rec.lines[2], [("Markdown", "8", "0", "0", "+3 / +0 / +0", "+4")])
            self.assertIn(("cloc vs git", f"{first[:7]} Markdown +4"), rec.of("detail"))

    def test_unexplained_drift_within_a_line_in_a_thousand_is_no_warning(self):
        # cloc's own diff can be a line off for a commit; that is not worth a
        # warning on every run of a large repository.
        with tempfile.TemporaryDirectory() as d:
            fx._git(d, "init", "-q", "-b", "main")
            fx._write(d, "long.md", "".join(f"line {i}\n" for i in range(1500)))
            fx._git(d, "add", ".")
            fx._git(d, "commit", "-q", "-m", "Long", date="2025-01-01T10:00:00+00:00")
            first = fx._git(d, "rev-parse", "HEAD")
            for extra, warnings in ((1, 0), (2, 1)):                       # 1,500 lines allow one and a half
                with self.subTest(extra=extra):
                    rec = Recorder()
                    with self.miscounting(first, "long.md", extra):
                        data = an.analyse(d, os.path.join(d, f"o{extra}.json"), os.path.join(d, f"c{extra}.json"),
                                          os.path.join(d, "t.json"), report=rec)
                    self.assertEqual(data["summary"]["reconciliation"]["Markdown"]["code"], extra)
                    self.assertEqual(len(rec.of("warn")), warnings)
                    self.assertEqual(rec.lines[2], [("Markdown", "1,500", "0", "0", f"+{extra} / +0 / +0", f"+{extra}")])
                    named = [value for label, value in rec.of("detail") if label == "cloc vs git"]
                    self.assertEqual(named, [f"{first[:7]} Markdown +2"] if warnings else [])

    def test_one_line_of_unexplained_drift_is_no_warning_however_small_the_language(self):
        # Ten lines of Swift allow a hundredth of a line by the share alone.
        with tempfile.TemporaryDirectory() as d:
            hashes = fx.make_repo(d)
            for extra, warnings in ((1, 0), (2, 1)):
                with self.subTest(extra=extra):
                    rec = Recorder()
                    with self.miscounting(hashes[1], "App/main.swift", extra):
                        an.analyse(d, os.path.join(d, f"o{extra}.json"), os.path.join(d, f"c{extra}.json"),
                                   os.path.join(d, "t.json"), report=rec)
                    self.assertEqual(len(rec.of("warn")), warnings)

    def test_only_the_languages_warned_of_have_their_commits_named(self):
        # A language cloc counts by other rules than git's lines would
        # otherwise fill the list with commits that are not the miscount.
        with tempfile.TemporaryDirectory() as d:
            hashes = fx.make_repo(d)
            rec = Recorder()
            with self.miscounting(hashes[1], "App/main.swift", 10), self.miscounting(hashes[0], "README.md", 1):
                data = an.analyse(d, os.path.join(d, "o.json"), os.path.join(d, "c.json"), os.path.join(d, "t.json"), report=rec)
            self.assertEqual({l: sum(v.values()) for l, v in data["summary"]["reconciliation"].items()}, {"Swift": 10, "Markdown": 1})
            self.assertEqual(rec.of("warn"), ["running totals drift from main's snapshot in 1 language beyond what its merges "
                                              "account for (-v shows the table)"])
            self.assertEqual([value for label, value in rec.of("detail") if label == "cloc vs git"], [f"{hashes[1][:7]} Swift +10"])

    def test_a_row_of_the_previous_cache_for_a_commit_of_too_many_files_is_measured_again(self):
        # Its net lines can agree with git's while files are missing from
        # it: the files cloc left out may have gained as many lines as they lost.
        with tempfile.TemporaryDirectory() as d:
            fx.make_repo(d)
            args = (d, os.path.join(d, "o.json"), os.path.join(d, "c.json"), os.path.join(d, "t.json"))
            first = an.analyse(*args, report=ui.Reporter())
            self.as_version_3(args[2])
            rec = Recorder()
            with mock.patch.object(an.cl, "MAX_DIFF_FILES", 1):          # the first two commits change two files each
                again = an.analyse(*args, report=rec)
            self.assertIn(("cache rows", "1 of the previous format kept, 2 to measure again"), rec.of("detail"))
            self.assertEqual(rec.of("done")[0][1], ("2 measured, 1 from cache",))
            self.assertEqual([c["lines"] for c in again["commits"]], [c["lines"] for c in first["commits"]])

    def as_version_3(self, cache_path, change=None):
        """Rewrite a cache file as the previous version's, after `change(commits)`."""
        with open(cache_path) as f:
            data = json.load(f)
        self.assertEqual(data["version"], 4)
        if change:
            change(data["commits"])
        with open(cache_path, "w") as f:
            json.dump({"version": 3, "commits": data["commits"]}, f)

    def test_rows_of_the_previous_cache_that_agree_with_git_are_kept(self):
        with tempfile.TemporaryDirectory() as d:
            fx.make_repo(d)
            args = (d, os.path.join(d, "o.json"), os.path.join(d, "c.json"), os.path.join(d, "t.json"))
            first = an.analyse(*args, report=ui.Reporter())
            self.as_version_3(args[2])
            rec = Recorder()
            again = an.analyse(*args, report=rec)
            self.assertEqual(rec.of("done")[0][1], ("0 measured, 3 from cache",))
            self.assertIn(("cache rows", "3 of the previous format kept, 0 to measure again"), rec.of("detail"))
            self.assertEqual([c["lines"] for c in again["commits"]], [c["lines"] for c in first["commits"]])
            with open(args[2]) as f:
                self.assertEqual(json.load(f)["version"], 4)

    def test_a_row_of_the_previous_cache_is_checked_as_the_run_reads_it(self):
        # A rename that changes language: cloc's row has the edit under the
        # old name, and agrees with git only once the run has put the whole
        # file under each name's own language.
        with tempfile.TemporaryDirectory() as d:
            fx.make_language_change_repo(d)
            args = (d, os.path.join(d, "o.json"), os.path.join(d, "c.json"), os.path.join(d, "t.json"))
            first = an.analyse(*args, report=ui.Reporter())
            self.assert_no_drift(first["summary"])
            self.as_version_3(args[2])
            rec = Recorder()
            an.analyse(*args, report=rec)
            self.assertIn(("cache rows", "3 of the previous format kept, 0 to measure again"), rec.of("detail"))

    def test_a_row_of_the_previous_cache_that_git_contradicts_is_measured_again(self):
        with tempfile.TemporaryDirectory() as d:
            hashes = fx.make_repo(d)
            args = (d, os.path.join(d, "o.json"), os.path.join(d, "c.json"), os.path.join(d, "t.json"))
            first = an.analyse(*args, report=ui.Reporter())

            def spoil(commits):
                # What a timed-out pass leaves: more lines added than the commit holds.
                commits[hashes[1]]["added"]["App/main.swift"]["code"] += 10
                commits["f" * 40] = commits[hashes[0]]                 # a commit this history does not hold
            self.as_version_3(args[2], spoil)
            rec = Recorder()
            again = an.analyse(*args, report=rec)
            self.assertEqual(rec.of("done")[0][1], ("1 measured, 2 from cache",))
            self.assertIn(("cache rows", "2 of the previous format kept, 1 to measure again"), rec.of("detail"))
            self.assertEqual([c["lines"] for c in again["commits"]], [c["lines"] for c in first["commits"]])
            self.assert_no_drift(again["summary"])
            self.assertEqual(rec.of("warn"), [])
            with open(args[2]) as f:
                saved = json.load(f)
            self.assertEqual((saved["version"], set(saved["commits"])), (4, set(hashes[:3])))

    def test_run_summary_reports_the_test_share_at_head(self):
        with tempfile.TemporaryDirectory() as d:
            fx.make_repo(d)
            rec = Recorder()
            an.analyse(d, os.path.join(d, "o.json"), os.path.join(d, "c.json"), os.path.join(d, "t.json"), report=rec)
            share = [r.plain for r in rec.rows if r.plain.startswith("Test code at main")]
            self.assertEqual(len(share), 1)
            self.assertIn(f"{fx.HEAD_TEST_SWIFT['code']:,} of {fx.HEAD_SWIFT['code'] + fx.HEAD_MARKDOWN['code']:,}", share[0])


class TestMissingCloc(unittest.TestCase):
    def test_raises_before_touching_git(self):
        real = shutil.which
        shutil.which = lambda name: None
        try:
            with self.assertRaises(an.cl.ClocMissing):
                an.analyse("/definitely/not/a/repo", "/dev/null", "/dev/null", "/dev/null")
        finally:
            shutil.which = real


SONNET, OPUS, HAIKU = "claude-sonnet-5-5", "claude-opus-5-5", "claude-haiku-5-5"
HASH_A, HASH_B = "a" * 40, "b" * 40
DAY, NEXT_DAY, EARLIER = "2026-11-20", "2026-11-21", "2026-11-10"


def output_record(output, model="claude-opus-5"):
    """One source's record of one day: `output` tokens of `model`, at no recorded effort."""
    return {"turns": 1, "models": {model: {"unrecorded": {
        "turns": 1, "input": 0, "output": output, "cache_read": 0, "cache_write": 0}}}}


def claude_archive(days):
    """An archive of Claude Code records, made as the readers make them. `days` is {date: (models, ties)}: models
    is [(model, effort, input tokens)] and ties is {commit hash: [(model, effort, input tokens)]}, tokens the
    record's models already hold."""
    built = {}
    for date, (models, ties) in days.items():
        for model, effort, n in models:
            tu.record(built, date, model, {"input": n, "output": 0, "cache_read": 0, "cache_write": 0}, effort=effort)
        for commit_hash, tied in ties.items():
            for model, effort, n in tied:
                tu.record_commit(built, date, commit_hash, None, model,
                                 {"input": n, "output": 0, "cache_read": 0, "cache_write": 0}, effort=effort)
    return {date: {"claude-code": record} for date, record in built.items()}


def commit_result(index, date, agent, lines, full_hash=None):
    """A commit as analyse() writes it, with the fields the attribution reads: made at noon UTC on `date`,
    changing `lines` lines of Swift."""
    return {"index": index, "full_hash": full_hash or f"{index:040x}", "date": date,
            "datetime": f"{date}T12:00:00+00:00", "agent": agent,
            "lines": {"Swift": [lines, 0, 0, 0, 0, 0]} if lines else {}}


# A day of Claude Code: Sonnet 5.5 at high 1,000,000 input, Opus 5.5 at xhigh 600,000, Haiku 5.5 at no recorded
# effort 300,000; 400,000 of the Sonnet tokens are tied to commit 0.
ARCHIVE_A = claude_archive({DAY: ([(SONNET, "high", 1_000_000), (OPUS, "xhigh", 600_000), (HAIKU, None, 300_000)],
                                  {HASH_A: [(SONNET, "high", 400_000)]})})
RESULTS_A = [commit_result(0, DAY, "Claude Sonnet 5.5", 10, HASH_A), commit_result(1, DAY, "Claude Sonnet 5.5", 30),
             commit_result(2, DAY, "Claude Opus 5.5 (1M)", 60)]


# These tests pin the rate arithmetic without the small-sample blend; TestSmallSampleSummary runs it at its defaults.
@mock.patch.multiple(at, SMALL_SAMPLE_LINES=0, SMALL_SAMPLE_SHARE=0)
class TestTokenSummary(unittest.TestCase):
    """The estimator works on plain dicts, so it needs no git fixture."""

    def results(self):
        # Two AI days and one human day. Row layout is
        # [codeAdded, codeRemoved, commentAdded, commentRemoved, blankAdded, blankRemoved].
        return [
            {"date": "2026-01-24", "agent": "Claude Opus 4.5", "lines": {"Swift": [80, 20, 0, 0, 0, 0]}},
            {"date": "2026-08-06", "agent": "Claude Opus 5", "lines": {"Swift": [40, 10, 0, 0, 0, 0]}},
            {"date": "2024-10-01", "agent": None, "lines": {"Swift": [500, 0, 0, 0, 0, 0]}},
            {"date": "2026-08-06", "agent": an.MISC, "lines": {}},
        ]

    def archive(self):
        return {"2026-08-06": {"claude-code": {"turns": 3, "models": {"claude-opus-5": {"unrecorded": {
            "turns": 3, "input": 0, "output": 500, "cache_read": 4500, "cache_write": 0}}}}}}

    def test_ratio_is_measured_tokens_over_covered_ai_churn(self):
        t = an.token_summary(self.archive(), self.results())
        # 5,000 tokens over 50 AI-attributed lines on 2026-08-06.
        self.assertEqual(t["ratio"], 100.0)

    def test_archived_days_are_measured(self):
        t = an.token_summary(self.archive(), self.results())
        self.assertIn(["2026-08-06", 5000, "m"], t["per_day"])
        self.assertEqual(t["measured_total"], 5000)
        self.assertEqual(t["measured_days"], 1)

    def test_uncovered_ai_days_are_estimated_at_the_ratio(self):
        t = an.token_summary(self.archive(), self.results())
        # 100 lines of AI churn on 2026-01-24 at 100 tokens per line.
        self.assertIn(["2026-01-24", 10000, "e"], t["per_day"])
        self.assertEqual(t["estimated_total"], 10000)
        self.assertEqual(t["lifetime_total"], 15000)

    def test_human_only_days_are_absent_not_estimated(self):
        t = an.token_summary(self.archive(), self.results())
        self.assertEqual([r for r in t["per_day"] if r[0] == "2024-10-01"], [])

    def test_derived_shares_and_coverage(self):
        t = an.token_summary(self.archive(), self.results())
        self.assertAlmostEqual(t["cache_read_share"], 0.9)
        self.assertEqual(t["output_per_line"], 10)      # 500 output over 50 lines changed
        self.assertEqual(t["coverage_start"], "2026-08-06")

    def test_the_lifetime_cost_adds_the_estimated_commit_priced_as_its_own_model(self):
        t = an.token_summary(self.archive(), self.results())
        # Opus 5: 500 output at $25/MTok plus 4,500 cache reads at $0.50/MTok.
        self.assertAlmostEqual(t["cost_usd"], 0.0125 + 0.00225)
        self.assertEqual(t["unpriced_tokens"], 0)
        # The measured day is 10 output and 90 cache reads a line. The estimated commit's 100 lines are 1,000 output
        # and 9,000 cache reads of Opus 4.5, which costs what Opus 5 does: 0.025 + 0.0045.
        self.assertAlmostEqual(t["lifetime_cost_usd"], 0.01475 + 0.0295)
        # Opus 4.1 costs three times as much ($75 output, $1.50 cache read): 0.075 + 0.0135, where scaling the
        # measured cost by the token ceiling would still give 0.04425.
        results = self.results()
        results[0]["agent"] = "Claude Opus 4.1"
        self.assertAlmostEqual(an.token_summary(self.archive(), results)["lifetime_cost_usd"], 0.01475 + 0.0885)

    def test_commits_meet_token_days_in_utc(self):
        # Token days are UTC days; a commit's date is its author's local one.
        results = [
            # 00:30 in UTC+2 is 22:30 UTC the day before: a measured day's lines.
            {"date": "2026-08-07", "datetime": "2026-08-07T00:30:00+02:00", "agent": "Claude Opus 5",
             "lines": {"Swift": [40, 10, 0, 0, 0, 0]}},
            # 23:30 in UTC-2 is 01:30 UTC the day after: an unarchived day's.
            {"date": "2026-08-06", "datetime": "2026-08-06T23:30:00-02:00", "agent": "Claude Opus 5",
             "lines": {"Swift": [20, 0, 0, 0, 0, 0]}},
        ]
        t = an.token_summary(self.archive(), results)
        self.assertEqual(t["ratio"], 100.0)             # 5,000 tokens over the 50 lines of UTC 2026-08-06
        self.assertEqual(t["per_day"], [["2026-08-06", 5000, "m"], ["2026-08-07", 2000, "e"]])
        self.assertEqual(t["output_per_line"], 10)      # 500 output over those 50 lines

    def test_an_empty_archive_yields_zeroes_not_a_crash(self):
        t = an.token_summary({}, self.results())
        self.assertEqual(t["ratio"], 0.0)
        self.assertEqual(t["lifetime_total"], 0)
        self.assertEqual(t["per_day"], [])
        self.assertIsNone(t["coverage_start"])
        self.assertEqual(t["energy_kwh"], 0.0)
        self.assertEqual(t["co2_kg"], 0.0)
        self.assertEqual((t["tied_tokens"], t["tied_commits"], t["unpriced_estimated_tokens"]), (0, 0, 0))

    def test_the_summary_counts_ties(self):
        t = an.token_summary(ARCHIVE_A, RESULTS_A)
        self.assertEqual((t["method"], t["tied_tokens"], t["tied_commits"]), (3, 400_000, 1))

    def test_the_summary_reads_the_shares_it_is_given(self):
        # With no shares handed in, nothing is tied and nothing estimated; the measured figures stay.
        t = an.token_summary(ARCHIVE_A, RESULTS_A, {})
        self.assertEqual((t["tied_tokens"], t["tied_commits"], t["measured_total"]), (0, 0, 1_900_000))
        self.assertAlmostEqual(t["cost_usd"], 4.43)

    def test_measured_figures_are_what_method_2_gave(self):
        # Two agents. Claude Code: 2026-08-05 converted from version 2, its one bucket unrecorded (input 100, output
        # 200, cache read 300, cache write 400 with no lifetime); 2026-08-06 recorded at high (input 500, of it 300
        # tied to commit 1, output 900, cache read 1,000, cache writes 200 at five minutes and 400 at an hour).
        # Codex CLI: 2026-08-06 gpt-5.5 (input 1,000, output 500, cache read 2,000) and 2026-08-07, a day with no
        # commits (input 400, output 100). A Claude commit on 2026-08-04 is estimated.
        days = {}
        tu.record(days, "2026-08-05", "claude-opus-5",
                  {"input": 100, "output": 200, "cache_read": 300, "cache_write": 400})
        tu.record(days, "2026-08-06", "claude-opus-5",
                  {"input": 500, "output": 900, "cache_read": 1000, "cache_write": 600, "write_5m": 200,
                   "write_1h": 400}, effort="high")
        tu.record_commit(days, "2026-08-06", f"{1:040x}", None, "claude-opus-5",
                         {"input": 300, "output": 0, "cache_read": 0, "cache_write": 0}, effort="high")
        codex = {}
        tu.record(codex, "2026-08-06", "gpt-5.5", {"input": 1000, "output": 500, "cache_read": 2000, "cache_write": 0})
        tu.record(codex, "2026-08-07", "gpt-5.5", {"input": 400, "output": 100, "cache_read": 0, "cache_write": 0})
        archive = {date: {"claude-code": record} for date, record in days.items()}
        for date, record in codex.items():
            archive.setdefault(date, {})["codex"] = record
        results = [commit_result(0, "2026-08-05", "Claude Opus 5", 20),
                   commit_result(1, "2026-08-06", "Claude Opus 5", 30), commit_result(2, "2026-08-06", "Codex", 40),
                   commit_result(3, "2026-08-06", None, 100), commit_result(4, "2026-08-04", "Claude Opus 5", 10)]
        t = an.token_summary(archive, results)
        # Claude Code 1,000 + 3,000, Codex CLI 3,500 + 500, on three days.
        self.assertEqual((t["measured_total"], t["measured_days"]), (8000, 3))
        # claude-opus-5 a million: $5 input, $25 output, $0.50 cache read, $6.25 a five-minute write, $10 an hour's.
        # A third of its recorded writes live five minutes, so the 400 unsaid cost 400 * (6.25 / 3 + 10 * 2 / 3) =
        # 3,500: 500 + 5,000 + 150 + 3,500 = 9,150 on the first day; 2,500 + 22,500 + 500 + 1,250 + 4,000 = 30,750 on
        # the second. gpt-5.5: $5 input, $30 output, $0.50 cache read: 5,000 + 15,000 + 1,000 = 21,000, then
        # 2,000 + 3,000 = 5,000. 65,900 a million.
        self.assertAlmostEqual(t["cost_usd"], 0.0659)
        # 300 + 1,000 + 2,000 cache reads of 8,000 tokens.
        self.assertAlmostEqual(t["cache_read_share"], 0.4125)
        # 1,100 + 600 output over the 30 + 20 + 40 lines the two agents changed on their measured days: 18.9.
        self.assertEqual(t["output_per_line"], 19)
        # 4,000 over Claude's 50 lines; 4,000 over Codex's 40.
        self.assertEqual([(s["key"], s["ratio"]) for s in t["sources"]], [("claude-code", 80.0), ("codex", 100.0)])

    def test_lifetime_cost_prices_each_estimated_commit_as_its_own_model(self):
        # Two measured days and one nobody measured. On the first, Sonnet 5.5 changed 100 lines and was given the
        # 1,200M Sonnet tokens, Opus 5.5 changed 50 and was given the 900M Opus ones; the 300M of the second day
        # landed on no commit, so every rate is scaled by 2,400 / 2,100 = 8/7. On the day nobody measured, Sonnet
        # 5.5's 70 lines are 12 x 70 x 8/7 = 960M Sonnet tokens at $2 a million; Opus 4.8 borrows its family's
        # 18 a line under its own id, 720M at $5; Haiku 4.5, a family never measured, the pool of 14 a line,
        # 192M Sonnet at $2 and 144M Opus 5.5 at $4. The Codex commit has no logs and the last no lines.
        archive = claude_archive({DAY: ([(SONNET, "high", 1_200_000_000), (OPUS, "high", 900_000_000)], {}),
                                  NEXT_DAY: ([(SONNET, "high", 300_000_000)], {})})
        results = [commit_result(0, DAY, "Claude Sonnet 5.5", 100), commit_result(1, DAY, "Claude Opus 5.5", 50),
                   commit_result(2, EARLIER, "Claude Sonnet 5.5", 70), commit_result(3, EARLIER, "Claude Opus 4.8", 35),
                   commit_result(4, EARLIER, "Claude Haiku 4.5", 21), commit_result(5, EARLIER, "Codex", 40),
                   commit_result(6, EARLIER, "Claude Sonnet 5.5", 0)]
        t = an.token_summary(archive, results)
        self.assertAlmostEqual(t["lifetime_cost_usd"] - t["cost_usd"], 1920 + 3600 + 384 + 576)
        self.assertEqual(t["estimated_total"], 2_016_000_000)
        self.assertEqual(t["unpriced_estimated_tokens"], 0)

    def test_an_estimate_for_a_model_with_no_price_is_counted_not_priced(self):
        # Sonnet 3.5 was never measured and borrows Sonnet 5.5's 100 a line, under claude-sonnet-3-5, which the
        # price table has no row for: its 20 lines are 2,000 tokens counted and not priced.
        archive = claude_archive({DAY: ([(SONNET, "high", 1000)], {})})
        results = [commit_result(0, DAY, "Claude Sonnet 5.5", 10), commit_result(1, EARLIER, "Claude Sonnet 3.5", 20)]
        t = an.token_summary(archive, results)
        self.assertEqual((t["estimated_total"], t["unpriced_estimated_tokens"]), (2000, 2000))
        self.assertAlmostEqual(t["cost_usd"], 0.002)
        self.assertAlmostEqual(t["lifetime_cost_usd"], t["cost_usd"])
        self.assertEqual(t["unpriced_tokens"], 0)


class TestSmallSampleSummary(unittest.TestCase):
    """The summary at the blend's defaults."""

    def test_a_name_measured_over_two_lines_estimates_near_the_pooled_figure_and_moves_no_measured_one(self):
        # On the measured day 1,000 Sonnet 5.5 lines were given 10,000,000 tokens and a 2-line Opus 4.6 commit
        # 3,000,000; 100 Opus 4.6 commits of 300 lines on a day nobody measured. The prior is 1,000 lines. The pool
        # is 13,000,000/1,002 a line; Opus 4.6 has no other name in its family, so its own 1,500,000 a line is
        # blended once, with the pool: (3,000,000 + 1,000 x pool)/1,002 = 15,942.17 a line, 478,265,027 for the
        # 30,000 lines (the attribution's tests give the arithmetic). Its own 1,500,000 a line would give
        # 45,000,000,000, and the pool 389,221,557.
        archive = claude_archive({DAY: ([(SONNET, "high", 10_000_000), ("claude-opus-4-6", "high", 3_000_000)], {})})
        results = [commit_result(0, DAY, "Claude Sonnet 5.5", 1000), commit_result(1, DAY, "Claude Opus 4.6", 2)]
        results += [commit_result(2 + i, EARLIER, "Claude Opus 4.6", 300) for i in range(100)]
        blended = an.token_summary(archive, results)
        with mock.patch.multiple(at, SMALL_SAMPLE_LINES=0, SMALL_SAMPLE_SHARE=0):
            unblended = an.token_summary(archive, results)
        self.assertEqual((blended["estimated_total"], unblended["estimated_total"]), (478_265_027, 45_000_000_000))
        # The measured figures are the blend's own: 13,000,000 over 1,002 lines, $20 of Sonnet and $15 of Opus 4.6.
        self.assertEqual(blended["sources"][0]["ratio"], 13_000_000 / 1002)
        self.assertEqual(blended["measured_total"], 13_000_000)
        self.assertAlmostEqual(blended["cost_usd"], 35.0)
        for key in ("measured_total", "measured_days", "cost_usd", "ratio", "cache_read_share", "output_per_line"):
            with self.subTest(key):
                self.assertEqual(blended[key], unblended[key])
        self.assertEqual([s["ratio"] for s in blended["sources"]], [s["ratio"] for s in unblended["sources"]])


class TestEnergyEstimate(unittest.TestCase):
    """Energy is the lifetime token ceiling split by the measured counter mix.

    The split matters: a generated token costs far more energy than a cache
    read, and this archive is 90% cache reads, so pricing them alike would
    overstate the answer several times over.
    """

    def archive(self, output, cache_read, cache_write, input_=0):
        return {"2026-08-06": {"claude-code": {"turns": 1, "models": {"claude-opus-5": {"unrecorded": {
            "turns": 1, "input": input_, "output": output,
            "cache_read": cache_read, "cache_write": cache_write}}}}}}

    def results(self):
        # 100 AI lines on the archived day, so ratio == measured_total / 100.
        return [{"date": "2026-08-06", "agent": "Claude Opus 5",
                 "lines": {"Swift": [100, 0, 0, 0, 0, 0]}}]

    def test_each_counter_is_priced_at_its_own_rate(self):
        # 1,000 of each: 1.0 + 0.1 + 0.02 Wh = 1.12 Wh = 0.00112 kWh.
        t = an.token_summary(self.archive(1000, 1000, 1000), self.results())
        self.assertAlmostEqual(t["energy_kwh"], 0.00112)

    def test_cache_reads_are_far_cheaper_than_generated_tokens(self):
        generated = an.token_summary(self.archive(1000, 0, 0), self.results())
        cached = an.token_summary(self.archive(0, 1000, 0), self.results())
        self.assertAlmostEqual(generated["energy_kwh"] / cached["energy_kwh"], 50.0)

    def test_co2_applies_the_grid_intensity_to_the_energy(self):
        t = an.token_summary(self.archive(1000, 1000, 1000), self.results())
        self.assertAlmostEqual(t["co2_kg"], 0.00112 * an.GRID_G_CO2E_PER_KWH / 1000)

    def test_energy_covers_the_lifetime_ceiling_not_only_measured_days(self):
        # An unarchived AI day doubles the lifetime total, so it must double
        # the energy: the estimate follows the ceiling the page displays.
        results = self.results() + [{"date": "2026-01-24", "agent": "Claude Opus 5",
                                     "lines": {"Swift": [100, 0, 0, 0, 0, 0]}}]
        one_day = an.token_summary(self.archive(1000, 1000, 1000), self.results())
        two_days = an.token_summary(self.archive(1000, 1000, 1000), results)
        self.assertEqual(two_days["lifetime_total"], 2 * one_day["lifetime_total"])
        self.assertAlmostEqual(two_days["energy_kwh"], 2 * one_day["energy_kwh"])


class TestTokensByCommit(unittest.TestCase):
    """Each commit's tokens: what the archive ties to it, its part of the rest of a measured day by the lines it
    changed, or an estimate for a day nobody measured; and what they cost."""

    def archive(self):
        # Opus 5 output: 4,000 on 2026-08-06 and 999 on 2026-08-08, a day whose one commit is human.
        return {"2026-08-06": {"claude-code": output_record(4000)}, "2026-08-08": {"claude-code": output_record(999)}}

    def results(self):
        return [
            {"index": 0, "date": "2026-08-06", "agent": "Claude Opus 5", "lines": {"Swift": [80, 20, 0, 0, 0, 0]}},
            {"index": 1, "date": "2026-08-06", "agent": "Claude Opus 5", "lines": {"Swift": [200, 100, 0, 0, 0, 0]}},
            {"index": 2, "date": "2026-08-06", "agent": None, "lines": {"Swift": [500, 0, 0, 0, 0, 0]}},
            {"index": 3, "date": "2026-08-06", "agent": an.MISC, "lines": {}},
            {"index": 4, "date": "2026-01-24", "agent": "Claude Opus 4.5", "lines": {"Swift": [50, 0, 0, 0, 0, 0]}},
            {"index": 5, "date": "2026-08-07", "agent": "Claude Opus 5", "lines": {"Swift": [10, 0, 0, 0, 0, 0]}},
            {"index": 6, "date": "2026-08-08", "agent": None, "lines": {"Swift": [10, 0, 0, 0, 0, 0]}},
        ]

    @staticmethod
    def figures(archive, results):
        return an.commit_figures(an.attribute_tokens(archive, results), archive)

    def split(self):
        return {index: f["tokens"] for index, f in self.figures(self.archive(), self.results()).items()}

    def test_a_measured_day_is_split_by_lines_changed(self):
        t = self.split()
        # 4,000 tokens over churn of 100 and 300 lines.
        self.assertEqual((t[0], t[1]), (1000, 3000))

    def test_human_and_merge_commits_get_nothing(self):
        t = self.split()
        self.assertNotIn(2, t)
        self.assertNotIn(3, t)

    def test_a_day_nobody_measured_is_estimated_at_the_agents_rate(self):
        # 4,999 measured tokens over the 400 lines Opus 5 changed on measured days is 12.4975 a line. Opus 4.5 was
        # never measured and borrows its family's rate: 50 lines are 624.875; Opus 5's 10 lines are 124.975.
        f = self.figures(self.archive(), self.results())
        self.assertEqual((f[4]["tokens"], f[4]["token_kind"]), (625, "e"))
        self.assertEqual((f[5]["tokens"], f[5]["token_kind"]), (125, "e"))

    def test_a_commit_draws_from_the_utc_day_it_was_made_on(self):
        results = [
            {"index": 0, "date": "2026-08-07", "datetime": "2026-08-07T00:30:00+02:00", "agent": "Claude Opus 5",
             "lines": {"Swift": [10, 0, 0, 0, 0, 0]}},
            {"index": 1, "date": "2026-08-06", "datetime": "2026-08-06T23:30:00-02:00", "agent": "Claude Opus 5",
             "lines": {"Swift": [10, 0, 0, 0, 0, 0]}},
        ]
        archive = {"2026-08-06": {"claude-code": output_record(1000)}}
        f = self.figures(archive, results)
        # The first is UTC 2026-08-06, the measured day; the second UTC 2026-08-07, estimated at 100 a line.
        self.assertEqual({i: (x["tokens"], x["token_kind"]) for i, x in f.items()}, {0: (1000, "m"), 1: (1000, "e")})

    def test_measured_tokens_on_a_day_without_ai_churn_stay_unattributed(self):
        self.assertNotIn(6, self.split())

    def test_each_commit_carries_its_tokens_its_tie_and_its_cost(self):
        figures = self.figures(ARCHIVE_A, RESULTS_A)
        # The rest of the day: Sonnet's 600,000 to the two Sonnet commits by 10:30 lines, Opus's 600,000 to the
        # Opus commit, Haiku's 300,000, which no commit credits, to all three by 10:30:60. Commit 0 holds Sonnet
        # 400,000 + 150,000 at $2 and Haiku 30,000 at $0.10 a million; commit 1 Sonnet 450,000 and Haiku 90,000;
        # commit 2 Opus 600,000 at $4 and Haiku 180,000.
        self.assertEqual(figures[0], {"tokens": 580_000, "token_kind": "m", "tokens_tied": 400_000, "cost_usd": 1.103})
        self.assertEqual((figures[1]["tokens"], figures[1]["cost_usd"]), (540_000, 0.909))
        self.assertEqual((figures[2]["tokens"], figures[2]["cost_usd"]), (780_000, 2.418))
        self.assertEqual((figures[1]["tokens_tied"], figures[2]["tokens_tied"]), (0, 0))
        # Every token of the day landed on a commit, so the commits' costs add up to the measured cost: 4.43.
        self.assertAlmostEqual(sum(f["cost_usd"] for f in figures.values()), 4.43)
        self.assertAlmostEqual(an.token_summary(ARCHIVE_A, RESULTS_A)["cost_usd"], 4.43)

    def test_a_tie_lands_on_a_commit_whatever_its_trailer(self):
        # A human commit and a merge, both tied; the 500 Sonnet tokens left go to the one Sonnet commit. $2 a million.
        archive = claude_archive({DAY: ([(SONNET, "high", 1000)],
                                        {HASH_A: [(SONNET, "high", 300)], HASH_B: [(SONNET, "high", 200)]})})
        results = [commit_result(0, DAY, None, 40, HASH_A), commit_result(1, DAY, an.MISC, 0, HASH_B),
                   commit_result(2, DAY, "Claude Sonnet 5.5", 10)]
        self.assertEqual(self.figures(archive, results), {
            0: {"tokens": 300, "token_kind": "m", "tokens_tied": 300, "cost_usd": 0.0006},
            1: {"tokens": 200, "token_kind": "m", "tokens_tied": 200, "cost_usd": 0.0004},
            2: {"tokens": 500, "token_kind": "m", "tokens_tied": 0, "cost_usd": 0.001}})

    def test_a_commit_estimated_only_is_kind_e_and_one_with_any_measured_share_is_m(self):
        # Of the measured day's 1,000 Sonnet tokens 200 are tied to commit 1, made on a day nobody measured; the 800
        # left go to commit 0's 10 lines. 1,000 measured over the 800 that landed on the day's commits is 1.25, so
        # 100 a line: commit 1 is its tie plus 20 lines estimated, commit 2 its 5 lines.
        archive = claude_archive({DAY: ([(SONNET, "high", 1000)], {HASH_A: [(SONNET, "high", 200)]})})
        results = [commit_result(0, DAY, "Claude Sonnet 5.5", 10),
                   commit_result(1, EARLIER, "Claude Sonnet 5.5", 20, HASH_A),
                   commit_result(2, EARLIER, "Claude Sonnet 5.5", 5)]
        f = self.figures(archive, results)
        self.assertEqual({i: (x["tokens"], x["token_kind"], x["tokens_tied"]) for i, x in f.items()},
                         {0: (800, "m", 0), 1: (2200, "m", 200), 2: (500, "e", 0)})

    def test_a_commit_with_no_share_has_no_figures(self):
        results = RESULTS_A + [commit_result(3, DAY, None, 50), commit_result(4, DAY, "Copilot", 50),
                               commit_result(5, EARLIER, "Claude Sonnet 5.5", 0)]
        self.assertEqual(sorted(self.figures(ARCHIVE_A, results)), [0, 1, 2])
        self.assertEqual(self.figures({}, results), {})

    def test_a_commit_without_any_date_is_measured_by_no_source(self):
        # Without a day the commit cannot meet a measured day, and must not be estimated under the date "".
        results = [{"index": 0, "date": "", "agent": "Claude Sonnet 5.5", "lines": {"Swift": [10, 0, 0, 0, 0, 0]}},
                   commit_result(1, DAY, "Claude Sonnet 5.5", 10)]
        self.assertEqual([(c["day"], c["source"]) for c in an.history_commits(results)],
                         [("", None), (DAY, "claude-code")])
        archive = claude_archive({DAY: ([(SONNET, "high", 1000)], {})})
        self.assertEqual(sorted(self.figures(archive, results)), [1])
        self.assertEqual(an.token_summary(archive, results)["per_day"], [[DAY, 1000, "m"]])

    def test_a_tie_and_an_estimate_are_each_priced_on_their_own_day(self):
        # A made-up price change: Sonnet 5.5's input costs $3 a million from 2026-11-15, $2 before. The measured day,
        # 2026-11-20, holds 1,000,000 Sonnet tokens, 400,000 of them tied to commit 1, made on 2026-11-10. The 600,000
        # left go to commit 0's 10 lines: $1.80. 1,000,000 over the 600,000 that landed on the day's commits is
        # 100,000 a line, so commit 1's 20 lines are 2,000,000 estimated. Its tie is priced on the record's day, at
        # $3: $1.20; its estimate on its own day, at $2: $4.
        later = {"input": 3.0, "cache_write": 6.0, "cache_read": 0.15, "output": 15.0}
        archive = claude_archive({DAY: ([(SONNET, "high", 1_000_000)], {HASH_A: [(SONNET, "high", 400_000)]})})
        results = [commit_result(0, DAY, "Claude Sonnet 5.5", 10),
                   commit_result(1, EARLIER, "Claude Sonnet 5.5", 20, HASH_A)]
        with mock.patch.dict(an.PRICE_CHANGES, {"claude-sonnet-5-5": [("2026-11-15", later)]}):
            f = self.figures(archive, results)
            t = an.token_summary(archive, results)
        self.assertEqual((f[0]["cost_usd"], f[1]["cost_usd"]), (1.8, 5.2))
        self.assertAlmostEqual(t["cost_usd"], 3.0)
        self.assertAlmostEqual(t["lifetime_cost_usd"], 7.0)

    def test_a_commits_unsaid_cache_writes_take_the_sources_recorded_share(self):
        # Opus 5: $6.25 a million for a five-minute write, $10 for an hour's. The first day records 250,000 of its
        # 1,000,000 writes at five minutes and 750,000 at an hour; the second records no lifetime, so its writes
        # split at that quarter: 0.25 * 6.25 + 0.75 * 10 = 9.0625 dollars a day. One Opus 5 commit a day.
        # OpenCode recorded 1,000,000 writes of the same model, all at five minutes: $6.25. A share over the whole
        # archive, 1,250,000 of 2,000,000 at five minutes, would make the second day 0.625 * 6.25 + 0.375 * 10 =
        # 7.65625.
        days = {}
        tu.record(days, "2026-08-05", "claude-opus-5", {"input": 0, "output": 0, "cache_read": 0,
                                                        "cache_write": 1_000_000, "write_5m": 250_000,
                                                        "write_1h": 750_000}, effort="high")
        tu.record(days, "2026-08-06", "claude-opus-5", {"input": 0, "output": 0, "cache_read": 0,
                                                        "cache_write": 1_000_000})
        opencode = {}
        tu.record(opencode, "2026-08-05", "claude-opus-5", {"input": 0, "output": 0, "cache_read": 0,
                                                            "cache_write": 1_000_000, "write_5m": 1_000_000})
        archive = {date: {"claude-code": record} for date, record in days.items()}
        archive["2026-08-05"]["opencode"] = opencode["2026-08-05"]
        results = [commit_result(0, "2026-08-05", "Claude Opus 5", 10),
                   commit_result(1, "2026-08-06", "Claude Opus 5", 10)]
        f = self.figures(archive, results)
        self.assertEqual((f[0]["cost_usd"], f[1]["cost_usd"]), (9.0625, 9.0625))
        self.assertAlmostEqual(an.token_summary(archive, results)["cost_usd"], 24.375)

    def test_the_history_as_the_attribution_sees_it(self):
        results = [
            {"index": 7, "full_hash": HASH_A, "date": "2026-08-07", "datetime": "2026-08-07T00:30:00+02:00",
             "agent": "Claude Opus 5", "lines": {"Swift": [3, 2, 0, 0, 0, 0]}},
            {"date": "2026-08-06", "agent": None, "lines": {"Swift": [1, 0, 0, 0, 0, 0]}},       # built by hand
            {"index": 9, "full_hash": HASH_B, "date": "2026-08-06", "datetime": "2026-08-06T10:00:00Z",
             "agent": an.MISC, "lines": {}},
            {"index": 10, "full_hash": "c" * 40, "date": "2026-08-06", "datetime": "not a time",
             "agent": "Cursor", "lines": {"Swift": [4, 0, 0, 0, 0, 0]}},
        ]
        # 2026-08-06T22:30:00Z is 1,786,055,400 seconds; 10:00 that day is 1,786,010,400.
        self.assertEqual(an.history_commits(results), [
            {"index": 7, "hash": HASH_A, "at": 1786055400, "day": "2026-08-06", "agent": "Claude Opus 5",
             "source": "claude-code", "churn": 5},
            {"index": 1, "hash": "", "at": None, "day": "2026-08-06", "agent": None, "source": None, "churn": 1},
            {"index": 9, "hash": HASH_B, "at": 1786010400, "day": "2026-08-06", "agent": an.MISC, "source": None,
             "churn": 0},
            {"index": 10, "hash": "c" * 40, "at": None, "day": "2026-08-06", "agent": "Cursor", "source": None,
             "churn": 4}])


def bucket_archive(rows):
    """An archive made as the readers make it. `rows` is [(source, date, model, effort, {counter: tokens}, turns)]:
    the counters not given are 0 and cache-write lifetimes may be among them; a bucket whose turns are None was
    converted from version 2 and carries none. The days' records are in the order the rows first name them."""
    built = {}
    for key, date, model, effort, given, turns in rows:
        days = built.setdefault(key, {})
        tu.record(days, date, model, {**tu.empty_counts(), **given}, turns=turns or 0, effort=effort)
        if turns is None:
            del days[date]["models"][model][effort or tu.UNRECORDED]["turns"]
    archive = {}
    for key, date, *_ in rows:
        archive.setdefault(date, {})[key] = built[key][date]
    return archive


def table(t, source="claude-code"):
    """One source's rows of a summary's by_model, {(model, effort): row}."""
    return {(r["model"], r["effort"]): r for r in t["by_model"] if r["source"] == source}


def backwards(value):
    """The same nested mappings with every one of them in the opposite order."""
    if isinstance(value, dict):
        return {k: backwards(v) for k, v in reversed(list(value.items()))}
    return value


M = 1_000_000

# Two measured days and one nobody measured, as in the attribution's own tests. On the first, Sonnet 5.5 changed 100
# lines and was given the 1,200 Sonnet tokens, Opus 5.5 changed 50 and was given the 900 Opus ones; the 300 of the
# second day landed on no commit, so every rate is scaled by 2,400 / 2,100 = 8/7. On the day nobody measured, Sonnet
# 5.5's 70 lines are 12 x 70 x 8/7 = 960 Sonnet tokens; Opus 4.8 borrows its family's 18 a line under its own id,
# 720; Haiku 4.5, a family never measured, the pool of 14 a line, 192 Sonnet and 144 Opus 5.5. The Codex commit has
# no logs and the last no lines.
HISTORY_RESULTS = [commit_result(0, DAY, "Claude Sonnet 5.5", 100), commit_result(1, DAY, "Claude Opus 5.5", 50),
                   commit_result(2, EARLIER, "Claude Sonnet 5.5", 70),
                   commit_result(3, EARLIER, "Claude Opus 4.8", 35),
                   commit_result(4, EARLIER, "Claude Haiku 4.5", 21), commit_result(5, EARLIER, "Codex", 40),
                   commit_result(6, EARLIER, "Claude Sonnet 5.5", 0)]


def history_rows(scale=1):
    """The history's buckets, each token `scale` tokens, as bucket_archive rows."""
    return [("claude-code", DAY, SONNET, "high", {"input": 1200 * scale}, 1),
            ("claude-code", DAY, OPUS, "high", {"input": 900 * scale}, 1),
            ("claude-code", NEXT_DAY, SONNET, "high", {"input": 300 * scale}, 1)]


# These tests pin the rate arithmetic without the small-sample blend; TestSmallSampleSummary runs it at its defaults.
@mock.patch.multiple(at, SMALL_SAMPLE_LINES=0, SMALL_SAMPLE_SHARE=0)
class TestByModel(unittest.TestCase):
    """The rows of the table of tokens by agent, model and effort: measured, of which the effort is estimated, and
    estimated for the days nobody measured; the turns that counted them, and what they cost."""

    def test_unrecorded_effort_follows_the_models_recorded_share_counter_by_counter(self):
        # Day 1 Sonnet 5.5: high input 600, output 100; xhigh input 200, output 300. Day 2 Sonnet 5.5 at no recorded
        # effort: input 400, divided 3:1 as the input was, and output 80, divided 1:3.
        archive = bucket_archive([("claude-code", DAY, SONNET, "high", {"input": 600, "output": 100}, 1),
                                  ("claude-code", DAY, SONNET, "xhigh", {"input": 200, "output": 300}, 1),
                                  ("claude-code", NEXT_DAY, SONNET, None, {"input": 400, "output": 80}, 1)])
        t = an.token_summary(archive, [])
        rows = table(t)
        self.assertEqual((rows[(SONNET, "high")]["tokens"], rows[(SONNET, "high")]["effort_estimated"]),
                         (700 + 300 + 20, 320))
        self.assertEqual((rows[(SONNET, "xhigh")]["tokens"], rows[(SONNET, "xhigh")]["effort_estimated"]),
                         (500 + 100 + 60, 160))
        self.assertNotIn((SONNET, "unrecorded"), rows)
        self.assertEqual(rows[(SONNET, "high")]["label"], "Sonnet 5.5")

    def test_a_model_with_none_recorded_follows_its_family_then_the_agent(self):
        # Opus 4.8's 100 input at no recorded effort. With Opus 5.5 recorded (10 at low, 30 at max), the family's
        # share; without, the agent's: Sonnet's 600 at high and 200 at xhigh.
        sonnet = [("claude-code", DAY, SONNET, "high", {"input": 600}, 1),
                  ("claude-code", DAY, SONNET, "xhigh", {"input": 200}, 1)]
        opus = [("claude-code", DAY, OPUS, "low", {"input": 10}, 1),
                ("claude-code", DAY, OPUS, "max", {"input": 30}, 1)]
        unrecorded = [("claude-code", NEXT_DAY, "claude-opus-4-8", None, {"input": 100}, 1)]
        for label, rows, expected in (("family", sonnet + opus + unrecorded, {"low": 25, "max": 75}),
                                      ("agent", sonnet + unrecorded, {"high": 75, "xhigh": 25})):
            with self.subTest(label):
                found = {effort: (row["tokens"], row["effort_estimated"])
                         for (model, effort), row in table(an.token_summary(bucket_archive(rows), [])).items()
                         if model == "claude-opus-4-8"}
                self.assertEqual(found, {effort: (n, n) for effort, n in expected.items()})

    def test_an_agent_that_records_no_effort_keeps_one_row_a_model(self):
        # Claude Code records an effort, which is nothing to Codex CLI's. gpt-5.5: $5 input, $30 output a million.
        archive = bucket_archive([("claude-code", DAY, SONNET, "high", {"input": 500}, 1),
                                  ("codex", DAY, "gpt-5.5", None, {"input": 1000, "output": 200}, 3),
                                  ("codex", NEXT_DAY, "gpt-5.4", None, {"input": 500}, 1)])
        rows = [r for r in an.token_summary(archive, [])["by_model"] if r["source"] == "codex"]
        self.assertEqual([{k: v for k, v in r.items() if k != "cost_usd"} for r in rows], [
            {"source": "codex", "label": "gpt-5.5", "model": "gpt-5.5", "effort": "unrecorded", "tokens": 1200,
             "effort_estimated": 0, "estimated": 0, "turns": 3, "turn_tokens": 1200},
            {"source": "codex", "label": "gpt-5.4", "model": "gpt-5.4", "effort": "unrecorded", "tokens": 500,
             "effort_estimated": 0, "estimated": 0, "turns": 1, "turn_tokens": 500}])
        self.assertAlmostEqual(rows[0]["cost_usd"], 0.011)

    def test_estimated_days_fill_the_estimated_column(self):
        t = an.token_summary(bucket_archive(history_rows()), HISTORY_RESULTS)
        rows = table(t)
        self.assertEqual((rows[(SONNET, "high")]["tokens"], rows[(SONNET, "high")]["estimated"]), (1500, 960 + 192))
        self.assertEqual((rows[(OPUS, "high")]["tokens"], rows[(OPUS, "high")]["estimated"]), (900, 144))
        self.assertEqual({k: rows[("claude-opus-4-8", "high")][k]
                          for k in ("tokens", "effort_estimated", "estimated", "turns", "turn_tokens")},
                         {"tokens": 0, "effort_estimated": 0, "estimated": 720, "turns": 0, "turn_tokens": 0})

    def test_an_estimated_cell_of_no_recorded_effort_is_divided_and_priced_in_its_parts(self):
        # Sonnet 5.5 at $2 a million input: 300M at high, 100M at xhigh and 400M at no recorded effort, all given to
        # the day's one commit's 10 lines. The 5 lines nobody measured are 150M high, 50M xhigh and 200M unrecorded;
        # every unrecorded part divides 3:1, measured and estimated alike.
        archive = bucket_archive([("claude-code", DAY, SONNET, "high", {"input": 300 * M}, 1),
                                  ("claude-code", DAY, SONNET, "xhigh", {"input": 100 * M}, 1),
                                  ("claude-code", DAY, SONNET, None, {"input": 400 * M}, 1)])
        results = [commit_result(0, DAY, "Claude Sonnet 5.5", 10), commit_result(1, EARLIER, "Claude Sonnet 5.5", 5)]
        t = an.token_summary(archive, results)
        rows = table(t)
        self.assertEqual(sorted(rows), [(SONNET, "high"), (SONNET, "xhigh")])
        self.assertEqual([rows[(SONNET, e)][k] for e in ("high", "xhigh") for k in ("tokens", "effort_estimated",
                                                                                   "estimated")],
                         [600 * M, 300 * M, 300 * M, 200 * M, 100 * M, 100 * M])
        self.assertAlmostEqual(rows[(SONNET, "high")]["cost_usd"], 1800)
        self.assertAlmostEqual(rows[(SONNET, "xhigh")]["cost_usd"], 600)
        self.assertAlmostEqual(t["lifetime_cost_usd"], 2400)

    def test_turns_come_only_from_buckets_that_counted_them(self):
        # Day 1: four Sonnet turns at high, 600 tokens. Day 2: a high bucket converted from version 2, which counted
        # none. Day 3: two turns at no recorded effort, which follow day 1's share to high, an effort they did not
        # say they ran at, so they count neither turns nor turn tokens.
        archive = bucket_archive([("claude-code", DAY, SONNET, "high", {"input": 300, "output": 100}, 3),
                                  ("claude-code", DAY, SONNET, "high", {"input": 200}, 1),
                                  ("claude-code", NEXT_DAY, SONNET, "high", {"input": 500}, None),
                                  ("claude-code", "2026-11-22", SONNET, None, {"input": 400}, 2)])
        row = table(an.token_summary(archive, []))[(SONNET, "high")]
        self.assertEqual({k: row[k] for k in ("tokens", "effort_estimated", "turns", "turn_tokens")},
                         {"tokens": 1500, "effort_estimated": 400, "turns": 4, "turn_tokens": 600})

    def test_a_counter_with_no_recorded_share_stays_unrecorded_and_its_bucket_counts_no_turns(self):
        # No output was recorded at an effort, so the unrecorded bucket's 50 output stay; its 100 input go to high.
        # Divided in part, the bucket lands whole in no row, and its two turns count in none.
        archive = bucket_archive([("claude-code", DAY, SONNET, "high", {"input": 600}, 1),
                                  ("claude-code", NEXT_DAY, SONNET, None, {"input": 100, "output": 50}, 2)])
        rows = table(an.token_summary(archive, []))
        keys = ("tokens", "effort_estimated", "turns", "turn_tokens")
        self.assertEqual({cell: tuple(row[k] for k in keys) for cell, row in rows.items()},
                         {(SONNET, "high"): (700, 100, 1, 600), (SONNET, "unrecorded"): (50, 0, 0, 0)})

    def test_a_divided_buckets_parts_keep_its_lifetimes_and_its_cost(self):
        # Opus 5: $5 input, $6.25 a five-minute write and $10 an hour's, a million. Day 1: high input 3M and 2M
        # writes at five minutes; low input 1M and 3M writes at an hour. Input divides 3:1 and writes 2:3. Day 2, no
        # recorded effort: input 4M, writes 10M of which 2M at five minutes, 1M at an hour and 7M unsaid, which split
        # at the source's half (4M of 8M recorded at five minutes). The high part is 3M input and 4M writes, 0.8M at
        # five minutes, 0.4M at an hour and 2.8M unsaid: 15 + 2.2 x 6.25 + 1.8 x 10 = 46.75. The low part is 1M input
        # and 6M writes, 1.2M, 0.6M and 4.2M: 5 + 3.3 x 6.25 + 2.7 x 10 = 52.625. The bucket whole: 20 + 5.5 x 6.25 +
        # 4.5 x 10 = 99.375, their sum. Day 1 costs 15 + 12.5 = 27.5 at high and 5 + 30 = 35 at low.
        archive = bucket_archive([
            ("claude-code", "2026-08-05", "claude-opus-5", "high",
             {"input": 3 * M, "cache_write": 2 * M, "write_5m": 2 * M}, 1),
            ("claude-code", "2026-08-05", "claude-opus-5", "low",
             {"input": 1 * M, "cache_write": 3 * M, "write_1h": 3 * M}, 1),
            ("claude-code", "2026-08-06", "claude-opus-5", None,
             {"input": 4 * M, "cache_write": 10 * M, "write_5m": 2 * M, "write_1h": 1 * M}, 1)])
        t = an.token_summary(archive, [])
        rows = table(t)
        self.assertEqual(sorted(rows), [("claude-opus-5", "high"), ("claude-opus-5", "low")])
        self.assertEqual([(rows[c]["tokens"], rows[c]["effort_estimated"]) for c in sorted(rows)],
                         [(12 * M, 7 * M), (11 * M, 7 * M)])
        self.assertAlmostEqual(rows[("claude-opus-5", "high")]["cost_usd"], 27.5 + 46.75)
        self.assertAlmostEqual(rows[("claude-opus-5", "low")]["cost_usd"], 35 + 52.625)
        self.assertAlmostEqual(t["cost_usd"], 161.875)

    def test_the_rows_add_up(self):
        # The history in millions, with a second day's bucket at no recorded effort: 100M input, which goes to high,
        # and 300M cache writes, which no effort recorded, so they stay. Claude Code measured 2,800M, of which 2,100M
        # landed: a scale of 4/3, which keeps every estimate whole. Codex CLI: 1,100M over its 10 lines measured, so
        # the history's 40 Codex lines nobody measured are 4,400M. Every part is a whole number, so the rounded rows
        # add up exactly.
        rows = history_rows(M) + [
            ("claude-code", NEXT_DAY, SONNET, None, {"input": 100 * M, "cache_write": 300 * M, "write_5m": 100 * M}, 1),
            ("codex", DAY, "gpt-5.5", None, {"input": 1000 * M, "output": 100 * M}, 1)]
        results = HISTORY_RESULTS + [commit_result(7, DAY, "Codex", 10)]
        t = an.token_summary(bucket_archive(rows), results)
        self.assertEqual((t["measured_total"], t["estimated_total"]), (3900 * M, 6752 * M))
        self.assertEqual(sum(r["tokens"] for r in t["by_model"]), t["measured_total"])
        self.assertEqual(sum(r["estimated"] for r in t["by_model"]), t["estimated_total"])
        self.assertAlmostEqual(sum(r["cost_usd"] for r in t["by_model"]), t["lifetime_cost_usd"], places=4)
        self.assertGreater(t["lifetime_cost_usd"], t["cost_usd"])
        self.assertEqual([(r["source"], r["model"], r["effort"], r["tokens"] // M, r["effort_estimated"] // M,
                           r["estimated"] // M) for r in t["by_model"]],
                         [("claude-code", SONNET, "high", 1600, 100, 1344), ("claude-code", OPUS, "high", 900, 0, 168),
                          ("claude-code", "claude-opus-4-8", "high", 0, 0, 840),
                          ("claude-code", SONNET, "unrecorded", 300, 0, 0),
                          ("codex", "gpt-5.5", "unrecorded", 1100, 0, 4400)])

    def test_rows_are_ordered_by_agent_then_size(self):
        # The history with 500 Haiku 5.5 tokens on the second day, which land nowhere: a scale of 2,900 / 2,100 =
        # 29/21. Sonnet's 70 lines are 1,160 and Haiku 4.5's 21 are 232 Sonnet and 174 Opus 5.5; Opus 4.8's 35 are
        # 870, more than Haiku 5.5 measured. Codex CLI's three rows of 300 are in order of model, then effort; Codex
        # CLI comes after Claude Code, as the registry has them, though the archive names it first.
        rows = [("codex", DAY, "gpt-5.5", "low", {"input": 300}, 1),
                ("codex", NEXT_DAY, "gpt-5.5", "high", {"input": 300}, 1),
                ("codex", "2026-11-22", "gpt-5.4", "high", {"input": 300}, 1)] + history_rows() + [
                ("claude-code", NEXT_DAY, HAIKU, "low", {"input": 500}, 1)]
        t = an.token_summary(bucket_archive(rows), HISTORY_RESULTS)
        self.assertEqual([(r["source"], r["model"], r["effort"], r["tokens"], r["estimated"]) for r in t["by_model"]],
                         [("claude-code", SONNET, "high", 1500, 1392), ("claude-code", OPUS, "high", 900, 174),
                          ("claude-code", "claude-opus-4-8", "high", 0, 870), ("claude-code", HAIKU, "low", 500, 0),
                          ("codex", "gpt-5.4", "high", 300, 0), ("codex", "gpt-5.5", "high", 300, 0),
                          ("codex", "gpt-5.5", "low", 300, 0)])

    def test_a_row_of_nothing_is_left_out_and_no_tokens_make_no_rows(self):
        archive = bucket_archive([("claude-code", DAY, SONNET, "high", {"input": 1000}, 1),
                                  ("claude-code", DAY, SONNET, "low", {"input": 0.4}, 1)])
        self.assertEqual([(r["model"], r["effort"]) for r in an.token_summary(archive, [])["by_model"]],
                         [(SONNET, "high")])
        self.assertEqual(an.token_summary({}, [])["by_model"], [])

    def test_the_very_same_rows_whatever_order_the_archive_comes_in(self):
        # Fractions whose sums come out differently to the last bit in another order, measured and estimated.
        archive = bucket_archive([
            ("claude-code", DAY, SONNET, "high", {"input": 0.1 * M, "output": 0.3 * M}, 1),
            ("claude-code", DAY, SONNET, "low", {"input": 0.2 * M, "cache_write": 0.7 * M, "write_5m": 0.1 * M}, 1),
            ("claude-code", NEXT_DAY, SONNET, None, {"input": 0.3 * M, "output": 0.1 * M, "cache_write": 0.3 * M}, 1),
            ("claude-code", NEXT_DAY, OPUS, None, {"input": 0.7 * M, "cache_read": 0.2 * M}, 1),
            ("claude-code", "2026-11-22", SONNET, "high", {"input": 0.3 * M, "cache_write": 0.1 * M}, 1),
            ("codex", DAY, "gpt-5.5", None, {"input": 0.1 * M, "output": 0.2 * M}, 1)])
        results = [commit_result(0, DAY, "Claude Sonnet 5.5", 7), commit_result(1, NEXT_DAY, "Claude Opus 5.5", 3),
                   commit_result(2, EARLIER, "Claude Opus 4.8", 11), commit_result(3, EARLIER, "Claude Sonnet 5.5", 13)]
        # Sonnet at high and low; Opus 5.5 and the Opus 4.8 estimate divided to both, with their cache reads, which
        # no effort recorded, left unrecorded; Codex CLI's one.
        expected = an.token_summary(archive, results)["by_model"]
        self.assertEqual(len(expected), 9)
        for a, r in ((backwards(archive), results), (archive, results[::-1]), (backwards(archive), results[::-1])):
            with self.subTest():
                self.assertEqual(an.token_summary(a, r)["by_model"], expected)


class TestCostEstimate(unittest.TestCase):
    """Measured counters priced per model at API list prices."""

    PRICED = ("input", "cache_write", "cache_read", "output")

    @staticmethod
    def archive(model, effort="unrecorded", date="2026-08-06", **counters):
        """One source's archive of one day with one bucket; `counters` may carry
        the cache-write lifetimes (write_5m, write_1h) beside the four."""
        bucket = {"turns": 1, "input": 0, "output": 0, "cache_read": 0, "cache_write": 0}
        bucket.update(counters)
        return {date: {"turns": 1, "models": {model: {effort: bucket}}}}

    def assertPricedBy(self, model, key, date=""):
        """`model` resolves to the price table's row `key` (None: to no row,
        and so to no price). The key is pinned, not only the four prices it
        stands for: rows that cost the same would otherwise stand in for each
        other. price_for adds a key of its own to the stored row's four."""
        self.assertEqual(an.price_key(model), key)
        price = an.price_for(model, date)
        if key is None:
            self.assertIsNone(price)
        else:
            self.assertEqual({k: price[k] for k in self.PRICED}, an.PRICE_USD_PER_MTOK[key])

    def test_each_counter_at_its_own_rate(self):
        # Opus 5: $5 input, $10 one-hour cache write, $0.50 cache read, $25 output per MTok.
        a = self.archive("claude-opus-5", input=1_000_000, cache_write=1_000_000, cache_read=1_000_000, output=1_000_000)
        self.assertAlmostEqual(an.cost_estimate(a)["measured_usd"], 5 + 10 + 0.5 + 25)

    def test_cache_reads_are_cheaper_on_fable_5_1_than_on_fable_5(self):
        self.assertAlmostEqual(an.cost_estimate(self.archive("claude-fable-5-1", cache_read=1_000_000))["measured_usd"], 0.25)
        self.assertAlmostEqual(an.cost_estimate(self.archive("claude-fable-5", cache_read=1_000_000))["measured_usd"], 1.0)

    def test_earlier_generations_price_by_family(self):
        self.assertAlmostEqual(an.cost_estimate(self.archive("claude-opus-4-6", output=1_000_000))["measured_usd"], 25)
        self.assertAlmostEqual(an.cost_estimate(self.archive("claude-sonnet-4-5", input=1_000_000))["measured_usd"], 3)
        self.assertAlmostEqual(an.cost_estimate(self.archive("claude-haiku-4-5-20251001", output=1_000_000))["measured_usd"], 5)

    def test_unknown_models_are_reported_not_guessed(self):
        cost = an.cost_estimate(self.archive("claude-mystery-9", output=1000, cache_read=500))
        self.assertEqual(cost["measured_usd"], 0)
        self.assertEqual(cost["unpriced_tokens"], 1500)

    # Every id the two vendors list for the families Codex CLI and Gemini CLI
    # report, and the row it must be priced by. A variant whose id extends a
    # shorter one's takes the shorter price unless it has a row of its own.
    VARIANTS = (
        ("gpt-6-astra", "gpt-6-astra"),
        ("gpt-5.6-sol", "gpt-5.6-sol"), ("gpt-5.6-terra", "gpt-5.6-terra"), ("gpt-5.6-luna", "gpt-5.6-luna"),
        ("gpt-5.6-cyber", "gpt-5.6-cyber"),
        ("gpt-5.5", "gpt-5.5"), ("gpt-5.5-pro", "gpt-5.5-pro"), ("gpt-5.5-cyber", "gpt-5.5-cyber"),
        ("gpt-5.4", "gpt-5.4"), ("gpt-5.4-mini", "gpt-5.4-mini"), ("gpt-5.4-nano", "gpt-5.4-nano"),
        ("gpt-5.4-pro", "gpt-5.4-pro"),
        ("gpt-5.3-codex", "gpt-5.3-codex"),
        ("gpt-5.2", "gpt-5.2"), ("gpt-5.2-pro", "gpt-5.2-pro"), ("gpt-5.1", "gpt-5.1"),
        ("gpt-5", "gpt-5"), ("gpt-5-mini", "gpt-5-mini"), ("gpt-5-nano", "gpt-5-nano"), ("gpt-5-pro", "gpt-5-pro"),
        ("gpt-5-search-api", "gpt-5"),                              # listed at gpt-5's price
        ("gpt-5-mini-2025-08-07", "gpt-5-mini"),                    # a dated snapshot
        ("gemini-3.8-flash", "gemini-3.8-flash"), ("gemini-3.7-flash", "gemini-3.7-flash"),
        ("gemini-3.6-flash", "gemini-3.6-flash"),
        ("gemini-3.5-flash", "gemini-3.5-flash"), ("gemini-3.5-flash-lite", "gemini-3.5-flash-lite"),
        ("gemini-3.1-pro-preview", "gemini-3.1-pro-preview"),
        ("gemini-3.1-pro-preview-customtools", "gemini-3.1-pro-preview"),   # listed together
        ("gemini-3.1-flash-lite", "gemini-3.1-flash-lite"),
        ("gemini-3-flash-preview", "gemini-3-flash-preview"),
        ("gemini-2.5-pro", "gemini-2.5-pro"), ("gemini-2.5-flash", "gemini-2.5-flash"),
        ("gemini-2.5-flash-lite", "gemini-2.5-flash-lite"),
        ("gpt-5.6", None), ("gpt-4o", None), ("o3", None), ("gemini-3.5", None), ("gemini-3-pro-preview", None),
        # Variants the pages do not list: another model, not a dated copy.
        ("gpt-5.1-codex-mini", None), ("gpt-5-codex", None), ("gpt-5.3-codex-spark", None),
        ("gemini-2.5-flash-image", None), ("gemini-2.5-flash-preview-tts", None),
        ("claude-sonnet-4-5-20250929", "claude-sonnet-4"),
        # The 4-generation Opus models are priced two ways: the original and
        # 4.1 at $15, 4.5 and later at $5. Sonnet 4 kept one price throughout.
        ("claude-opus-4-20250514", "claude-opus-4"), ("claude-opus-4", "claude-opus-4"),
        ("claude-opus-4-1-20250805", "claude-opus-4-1"),
        ("claude-opus-4-5", "claude-opus-4-5"), ("claude-opus-4-5-20251101", "claude-opus-4-5"),
        ("claude-opus-4-6", "claude-opus-4-6"), ("claude-opus-4-7", "claude-opus-4-7"),
        ("claude-opus-4-8", "claude-opus-4-8"),
        ("claude-sonnet-4-20250514", "claude-sonnet-4"), ("claude-sonnet-4-6", "claude-sonnet-4"),
        # A point release whose id extends its predecessor's has a row of its
        # own: Opus 5.5 costs less than Opus 5, and Sonnet 5.5's price only
        # happens to match Sonnet 5's.
        ("claude-opus-5-5", "claude-opus-5-5"), ("claude-sonnet-5-5", "claude-sonnet-5-5"),
        ("claude-mythos-5-1", "claude-mythos-5-1"), ("claude-mythos-5", "claude-mythos-5"),
        # Claude Code's 1M context alias costs the same as the model.
        ("claude-opus-4-6[1m]", "claude-opus-4-6"), ("claude-opus-5[1M]", "claude-opus-5"),
        # Any other bracketed suffix is not that alias.
        ("claude-opus-5[]", None), ("gpt-5[high]", None), ("claude-opus-5[1m-x]", None),
    )

    def test_the_claude_4_generation_is_priced_at_its_list_prices(self):
        # platform.claude.com/docs/en/about-claude/pricing, read 2026-09-17.
        # Input, one-hour cache write, cache hit, output.
        original, later, sonnet = (15, 30, 1.5, 75), (5, 10, 0.5, 25), (3, 6, 0.3, 15)
        for model, row in (("claude-opus-4-20250514", original), ("claude-opus-4-1", original),
                           ("claude-opus-4", original),
                           ("claude-opus-4-5", later), ("claude-opus-4-6", later),
                           ("claude-opus-4-7", later), ("claude-opus-4-8", later),
                           ("claude-opus-4-6[1m]", later),
                           ("claude-sonnet-4-20250514", sonnet), ("claude-sonnet-4-5", sonnet),
                           ("claude-sonnet-4-6", sonnet)):
            with self.subTest(model=model):
                price = an.price_for(model)
                self.assertEqual(tuple(price[k] for k in ("input", "cache_write", "cache_read", "output")), row)

    def test_the_claude_5_generation_is_priced_at_its_list_prices(self):
        # platform.claude.com/docs/en/about-claude/pricing, read 2026-11-28.
        # Input, one-hour cache write, cache hit, output. Cache hits are 0.1x
        # input except on Fable and Mythos 5.1 and 5.2 (0.025x) and on Opus 5.5
        # and Sonnet 5.5 (0.05x), so no single rule derives every row from
        # its input price.
        fable_5_1, fable_5 = (10, 20, 0.25, 50), (10, 20, 1, 50)
        for model, row in (("claude-fable-5-1", fable_5_1), ("claude-mythos-5-1", fable_5_1),
                           ("claude-fable-5", fable_5), ("claude-mythos-5", fable_5),
                           ("claude-opus-5-5", (4, 8, 0.2, 20)), ("claude-opus-5", (5, 10, 0.5, 25)),
                           ("claude-sonnet-5-5", (2, 4, 0.1, 10)), ("claude-sonnet-5", (2, 4, 0.2, 10)),
                           ("claude-opus-5-5[1m]", (4, 8, 0.2, 20))):
            with self.subTest(model=model):
                price = an.price_for(model)
                self.assertIsNotNone(price)
                self.assertEqual(tuple(price[k] for k in ("input", "cache_write", "cache_read", "output")), row)

    def test_the_claude_5_point_releases_have_rows_of_their_own(self):
        # The same page: Fable 5.2 and Mythos 5.2 cost less than 5.1, and Haiku 5.5
        # (at its tier for prompts up to 100,000 tokens) has a row at all.
        for model, row in (("claude-fable-5-2", (8, 16, 0.2, 40)), ("claude-mythos-5-2", (8, 16, 0.2, 40)),
                           ("claude-sonnet-5-5", (2, 4, 0.1, 10)), ("claude-haiku-5-5", (0.1, 0.2, 0.01, 0.5)),
                           ("claude-fable-5-1", (10, 20, 0.25, 50)), ("claude-fable-5", (10, 20, 1, 50))):
            with self.subTest(model=model):
                price = an.price_for(model, "2026-11-28")
                self.assertIsNotNone(price)
                self.assertEqual(tuple(price[k] for k in self.PRICED), row)

    def test_a_five_minute_write_costs_less_on_claude_and_the_same_elsewhere(self):
        self.assertEqual(an.price_for("claude-opus-5")["cache_write_5m"], 6.25)
        for model in ("gpt-5.6-sol", "gpt-5.5", "gemini-2.5-pro"):
            with self.subTest(model=model):
                self.assertEqual(an.price_for(model)["cache_write_5m"], an.price_for(model)["cache_write"])

    def test_every_claude_row_has_the_pages_five_minute_write_price(self):
        # The page's 5-minute column (1.25x input on every row), by model id.
        for model, five_minute in (("claude-fable-5-2", 10), ("claude-mythos-5-2", 10),
                                   ("claude-fable-5-1", 12.5), ("claude-fable-5", 12.5),
                                   ("claude-opus-5-5", 5), ("claude-opus-5", 6.25), ("claude-opus-4-8", 6.25),
                                   ("claude-opus-4-1", 18.75), ("claude-opus-4", 18.75),
                                   ("claude-sonnet-5-5", 2.5), ("claude-sonnet-5", 2.5), ("claude-sonnet-4-6", 3.75),
                                   ("claude-haiku-5-5", 0.125), ("claude-haiku-4-5", 1.25),
                                   # however the provider spells the id
                                   ("us.anthropic.claude-opus-4-1-20250805-v1:0", 18.75),
                                   ("anthropic/claude-sonnet-4.5", 3.75), ("claude-opus-5[1m]", 6.25)):
            with self.subTest(model=model):
                self.assertAlmostEqual(an.price_for(model)["cache_write_5m"], five_minute)

    def test_a_five_minute_write_follows_the_row_in_force_on_the_date(self):
        # gemini-3.7-flash's prices rise on 2027-01-01, and Gemini has no 5-minute write.
        self.assertEqual(an.price_for("gemini-3.7-flash", "2026-12-31")["cache_write_5m"], 0.75)
        self.assertEqual(an.price_for("gemini-3.7-flash", "2027-01-01")["cache_write_5m"], 1.5)

    def test_price_for_leaves_the_stored_rows_alone(self):
        # A row that price_for added a key to, or handed out as it is, would show here.
        stored = list(an.PRICE_USD_PER_MTOK.items()) + [
            (key, row) for key, later in an.PRICE_CHANGES.items() for _, row in later]
        for key, row in stored:
            with self.subTest(row=key):
                self.assertIsNot(an.price_for(key, "2099-01-01"), row)
                self.assertIsNot(an.price_for(key), row)
        for key, row in stored:
            with self.subTest(row=key):
                self.assertEqual(set(row), set(self.PRICED))

    def test_family_is_the_id_before_its_version(self):
        self.assertEqual({an.family(m) for m in ("claude-opus-5-5", "claude-opus-4-8",
                                                 "us.anthropic.claude-opus-4-1-20250805-v1:0")}, {"claude-opus"})
        self.assertEqual(an.family("anthropic/claude-haiku-4.5"), "claude-haiku")
        self.assertEqual(an.family("gpt-5.6-sol"), "gpt")
        self.assertEqual(an.family("gemini-2.5-pro"), "gemini")
        self.assertEqual(an.family("mystery"), "mystery")

    def test_recorded_lifetimes_are_priced_each_at_their_own_rate(self):
        # Opus 5: $5 input, so $6.25 for a 5-minute write and $10 for a 1-hour one.
        a = self.archive("claude-opus-5", "high", cache_write=1_000_000, write_5m=400_000, write_1h=600_000)
        self.assertAlmostEqual(an.cost_estimate(a)["measured_usd"], 0.4 * 6.25 + 0.6 * 10)

    def test_writes_with_no_recorded_lifetime_follow_the_models_recorded_share(self):
        a = self.archive("claude-opus-5", "high", cache_write=1_000_000, write_5m=400_000, write_1h=600_000)
        a |= self.archive("claude-opus-5", date="2026-08-07", cache_write=1_000_000)
        self.assertAlmostEqual(an.cost_estimate(a)["measured_usd"], 2 * 8.5)

    def test_a_model_with_none_recorded_follows_its_family_then_the_source(self):
        # Day 1: claude-opus-5 has 400,000 5-minute and 600,000 1-hour writes recorded, and
        # claude-sonnet-5 1,000,000 recorded as 5-minute. Day 2 adds one bucket of 1,000,000
        # writes with no lifetime, which records nothing and so leaves every share as it was.
        day_one = self.archive("claude-opus-5", "high", cache_write=1_000_000, write_5m=400_000, write_1h=600_000)
        day_one["2026-08-06"]["models"] |= self.archive(
            "claude-sonnet-5", cache_write=1_000_000, write_5m=1_000_000)["2026-08-06"]["models"]
        base = an.cost_estimate(day_one)["measured_usd"]
        self.assertAlmostEqual(base, (0.4 * 6.25 + 0.6 * 10) + 2.5)             # sonnet's 1M at $2.50

        # claude-opus-4-8 has no writes recorded, its family (claude-opus) 400,000 of 1,000,000: $5
        # input, so 0.4 * $6.25 + 0.6 * $10. The source's own share would give 0.7 * 6.25 + 0.3 * 10.
        opus = an.cost_estimate(day_one | self.archive("claude-opus-4-8", date="2026-08-07", cache_write=1_000_000))
        self.assertAlmostEqual(opus["measured_usd"] - base, 0.4 * 6.25 + 0.6 * 10)

        # claude-haiku-4-5 has no family recorded either, so it takes the source's: 1,400,000 of
        # 2,000,000, 0.7. $1 input, so 0.7 * $1.25 + 0.3 * $2.
        haiku = an.cost_estimate(day_one | self.archive("claude-haiku-4-5", date="2026-08-07", cache_write=1_000_000))
        self.assertAlmostEqual(haiku["measured_usd"] - base, 0.7 * 1.25 + 0.3 * 2)

    def test_the_share_of_a_model_the_archive_does_not_hold_falls_through_like_any_other(self):
        # claude-opus-5 recorded 400,000 of 1,000,000 as 5-minute; gpt-5.6-sol all 1-hour.
        a = self.archive("claude-opus-5", "high", cache_write=1_000_000, write_5m=400_000, write_1h=600_000)
        a["2026-08-06"]["models"] |= self.archive(
            "gpt-5.6-sol", cache_write=1_000_000, write_1h=1_000_000)["2026-08-06"]["models"]
        share = an.five_minute_shares(a)
        self.assertAlmostEqual(share("claude-opus-4-8"), 0.4)       # its family's
        self.assertAlmostEqual(share("claude-haiku-4-5"), 0.2)      # no family held: the source's
        self.assertEqual(an.five_minute_shares({})("claude-opus-5"), 0.0)

    def test_a_models_own_share_wins_over_its_familys_however_the_id_is_spelled(self):
        # claude-opus-5 recorded 0.4 5-minute; claude-opus-4-8 recorded all 1-hour, so the family's is 0.2.
        day_one = self.archive("claude-opus-5", "high", cache_write=1_000_000, write_5m=400_000, write_1h=600_000)
        day_one["2026-08-06"]["models"] |= self.archive(
            "claude-opus-4-8", cache_write=1_000_000, write_1h=1_000_000)["2026-08-06"]["models"]
        base = an.cost_estimate(day_one)["measured_usd"]
        self.assertAlmostEqual(base, (0.4 * 6.25 + 0.6 * 10) + 10)
        for model in ("claude-opus-5", "anthropic/claude-opus-5", "claude-opus-5[1m]"):
            with self.subTest(model=model):
                cost = an.cost_estimate(day_one | self.archive(model, date="2026-08-07", cache_write=1_000_000))
                self.assertAlmostEqual(cost["measured_usd"] - base, 0.4 * 6.25 + 0.6 * 10)       # not 0.2 * 6.25 + 0.8 * 10

    def test_a_bucket_half_recorded_fills_only_its_other_half(self):
        a = self.archive("claude-opus-5", "high", cache_write=1_000_000, write_5m=500_000)
        self.assertAlmostEqual(an.cost_estimate(a)["measured_usd"], 6.25)        # share 1.0: the other half is 5-minute too

    def test_with_no_lifetime_recorded_anywhere_writes_cost_the_one_hour_rate(self):
        self.assertAlmostEqual(an.cost_estimate(self.archive("claude-opus-5", cache_write=1_000_000))["measured_usd"], 10)

    def test_the_share_reads_the_efforts_and_days_of_the_one_model(self):
        a = self.archive("claude-opus-5", "high", cache_write=1_000_000, write_5m=1_000_000)
        a |= self.archive("claude-opus-5", "low", date="2026-08-07", cache_write=1_000_000, write_1h=1_000_000)
        a |= self.archive("claude-opus-5", "max", date="2026-08-08", cache_write=2_000_000)
        # Half of the recorded 2,000,000 are 5-minute: 6.25 + 10 + 2 * (0.5 * 6.25 + 0.5 * 10).
        self.assertAlmostEqual(an.cost_estimate(a)["measured_usd"], 6.25 + 10 + 2 * 8.125)

    def test_writes_cost_the_same_whatever_their_lifetime_off_claude(self):
        a = self.archive("claude-opus-5", "high", cache_write=1_000_000, write_5m=1_000_000)
        a |= self.archive("gpt-5.6-sol", date="2026-08-07", cache_write=1_000_000)
        self.assertAlmostEqual(an.cost_estimate(a)["measured_usd"], 6.25 + 5)       # gpt-5.6-sol: $5 a write

    def test_an_unpriced_model_reports_its_four_counters_not_its_lifetimes(self):
        a = self.archive("claude-mystery-9", cache_write=1000, write_5m=400, write_1h=600, output=100)
        self.assertEqual(an.cost_estimate(a), {"measured_usd": 0.0, "unpriced_tokens": 1100})

    def test_each_variant_resolves_to_its_own_row(self):
        for model, row in self.VARIANTS:
            with self.subTest(model=model):
                self.assertPricedBy(model, row)

    # Ids as a provider or a router spells them, and the row each is priced by.
    # The spelling goes; the rule that a variant word never falls back to its
    # base model's price stays.
    PROVIDER_IDS = (
        ("openai/gpt-5.5", "gpt-5.5"),
        ("anthropic/claude-opus-5", "claude-opus-5"),
        ("google/gemini-2.5-pro", "gemini-2.5-pro"),
        ("models/gemini-2.5-pro", "gemini-2.5-pro"),
        ("openrouter/openai/gpt-5.5", "gpt-5.5"),
        ("openrouter/anthropic/claude-opus-5", "claude-opus-5"),
        ("anthropic/claude-opus-4.1", "claude-opus-4-1"),                   # OpenRouter's dotted version
        ("anthropic/claude-sonnet-4.5", "claude-sonnet-4"),
        ("anthropic.claude-opus-4-1-20250805-v1:0", "claude-opus-4-1"),     # Bedrock
        ("us.anthropic.claude-sonnet-4-5-20250929-v1:0", "claude-sonnet-4"),
        ("eu.anthropic.claude-haiku-4-5-20251001-v1:0", "claude-haiku-4-5"),
        ("apac.anthropic.claude-opus-5-v1", "claude-opus-5"),
        ("global.anthropic.claude-opus-5", "claude-opus-5"),
        ("us-gov.anthropic.claude-opus-5-v1:0", "claude-opus-5"),
        ("claude-opus-5@20260101", "claude-opus-5"),                        # Vertex
        ("claude-opus-4-1@20250805", "claude-opus-4-1"),
        ("publishers/anthropic/models/claude-opus-5@20260101", "claude-opus-5"),
        ("projects/p/locations/us-central1/publishers/google/models/gemini-2.5-flash", "gemini-2.5-flash"),
        # Variants stay unpriced however they are spelled.
        ("openai/gpt-5.1-codex-mini", None), ("openrouter/openai/gpt-5-codex", None),
        ("google/gemini-2.5-flash-image", None), ("models/gemini-2.5-flash-preview-tts", None),
        ("us.openai.gpt-5.3-codex-spark", None), ("gpt-5.1-codex-mini@2026", None),
        ("openai/gpt-5-mini", "gpt-5-mini"), ("google/gemini-2.5-flash-lite", "gemini-2.5-flash-lite"),
        # Router suffixes change the price ('…:free'), so they are not stripped.
        ("openai/gpt-5.5:free", None), ("anthropic/claude-opus-5:thinking", None),
        # ...even when the rest would fall back to a shorter row: claude-opus-4-1 is
        # not claude-opus-4, and '1:thinking' is no dated tail.
        ("anthropic/claude-opus-4.1:thinking", None), ("anthropic/claude-sonnet-4.5:free", None),
        ("claude-opus-4-1:thinking", None), ("gpt-5.5:online", None),
        # Bedrock's version tail is the one colon that is not a router suffix.
        ("us.anthropic.claude-opus-4-1-20250805-v1:0", "claude-opus-4-1"),
        ("claude-opus-4-1@20250805:thinking", None),
        ("anthropic.claude-opus-4-1-20250805-v12:0", "claude-opus-4-1"), ("claude-opus-4-1:0", None),
        # Not a provider spelling of a known model.
        ("openai/", None), ("anthropic.", None), ("@20260101", None), ("mystery/claude-mystery-9", None),
    )

    def test_provider_spellings_resolve_to_the_bare_models_row(self):
        for model, row in self.PROVIDER_IDS:
            with self.subTest(model=model):
                self.assertPricedBy(model, row)

    def test_a_provider_spelling_is_priced_on_the_date_like_the_bare_id(self):
        self.assertEqual(an.price_for("google/gemini-3.7-flash", "2027-01-01")["cache_read"], 0.15)

    def test_the_archive_and_summary_keep_the_id_as_the_agent_wrote_it(self):
        days = {}
        tu.record(days, "2026-09-01", "openrouter/openai/gpt-5.5", {"input": 1_000_000, "output": 0,
                                                                      "cache_read": 0, "cache_write": 0})
        self.assertEqual(list(days["2026-09-01"]["models"]), ["openrouter/openai/gpt-5.5"])
        archive = {date: {"codex": day} for date, day in days.items()}
        t = an.token_summary(archive, [])
        self.assertEqual(t["sources"][0]["top_model"], "openrouter/openai/gpt-5.5")
        self.assertAlmostEqual(t["cost_usd"], 5.0)
        self.assertEqual(t["unpriced_tokens"], 0)

    def test_openai_cache_writes_have_their_own_rate(self):
        # gpt-5.6-sol: $4 input, $5 cache write, $0.40 cached input, $20 output per MTok.
        a = self.archive("gpt-5.6-sol", input=1_000_000, cache_write=1_000_000, cache_read=1_000_000, output=1_000_000)
        self.assertAlmostEqual(an.cost_estimate(a)["measured_usd"], 4 + 5 + 0.4 + 20)

    def test_gemini_is_priced_at_its_base_tier(self):
        # gemini-2.5-pro up to 200k tokens: $1.25 input, $0.125 cached, $10 output.
        a = self.archive("gemini-2.5-pro", input=1_000_000, cache_read=1_000_000, output=1_000_000)
        self.assertAlmostEqual(an.cost_estimate(a)["measured_usd"], 1.25 + 0.125 + 10)

    def test_a_scheduled_price_change_applies_from_its_date(self):
        before = self.archive("gemini-3.8-flash", input=1_000_000, output=1_000_000)
        after = {"2027-01-01": before["2026-08-06"]}
        self.assertAlmostEqual(an.cost_estimate(before)["measured_usd"], 0.75 + 3.75)
        self.assertAlmostEqual(an.cost_estimate(after)["measured_usd"], 1.50 + 7.50)
        self.assertEqual(an.price_for("gemini-3.7-flash", "2026-12-31")["cache_read"], 0.075)
        self.assertEqual(an.price_for("gemini-3.7-flash", "2027-01-01")["cache_read"], 0.15)
        self.assertPricedBy("gemini-3.5-flash", "gemini-3.5-flash", "2027-06-01")

    def test_empty_archive_costs_nothing(self):
        self.assertEqual(an.cost_estimate({}), {"measured_usd": 0.0, "unpriced_tokens": 0})

    def test_the_cost_is_the_same_whatever_order_the_archive_comes_in(self):
        # Opus 5 input at $5 a million: 20,000, 40,000 and 60,000 tokens cost 0.1, 0.2 and 0.3, whose float sum
        # depends on the order it is made in (0.1 + 0.2 + 0.3 is not 0.3 + 0.2 + 0.1). Three days, and one day of
        # three buckets.
        def bucket(n):
            return {"turns": 1, "input": n, "output": 0, "cache_read": 0, "cache_write": 0}
        days = {f"2026-08-0{i + 1}": {"turns": 1, "models": {"claude-opus-5": {"high": bucket(n)}}}
                for i, n in enumerate((20_000, 40_000, 60_000))}
        one_day = {"2026-08-01": {"turns": 3, "models": {
            "claude-opus-5": {"high": bucket(20_000), "low": bucket(40_000)},
            "claude-opus-5[1m]": {"high": bucket(60_000)}}}}

        def backwards(value):
            return {k: backwards(v) for k, v in reversed(list(value.items()))} if isinstance(value, dict) else value
        for label, archive in (("days", days), ("buckets", one_day)):
            with self.subTest(label):
                self.assertEqual(an.cost_estimate(archive)["measured_usd"],
                                 an.cost_estimate(backwards(archive))["measured_usd"])

    def test_one_cell_is_priced_on_its_date_with_the_share_it_is_given(self):
        # Opus 5: $5 input, $6.25 a five-minute write and $10 an hour's. Writes with no lifetime split at the share.
        cell = {"input": 1_000_000, "output": 0, "cache_read": 0, "cache_write": 1_000_000}
        self.assertAlmostEqual(an.counts_cost("claude-opus-5", cell, "2026-08-06", 0.4), 5 + 0.4 * 6.25 + 0.6 * 10)
        self.assertAlmostEqual(an.counts_cost("claude-opus-5", cell, "2026-08-06", 0.0), 5 + 10)
        # Recorded lifetimes keep their own price: half at five minutes, and the other half unsaid at a share of 0.
        half = dict(cell, input=0, write_5m=500_000, write_1h=0)
        self.assertAlmostEqual(an.counts_cost("claude-opus-5", half, "2026-08-06", 0.0), 0.5 * 6.25 + 0.5 * 10)
        # gemini-3.8-flash's input rises from $0.75 to $1.50 on 2027-01-01.
        gemini = dict(cell, cache_write=0)
        self.assertAlmostEqual(an.counts_cost("gemini-3.8-flash", gemini, "2026-12-31", 0.0), 0.75)
        self.assertAlmostEqual(an.counts_cost("gemini-3.8-flash", gemini, "2027-01-01", 0.0), 1.5)
        self.assertIsNone(an.counts_cost("claude-mystery-9", cell, "2026-08-06", 0.0))


# These tests pin the rate arithmetic without the small-sample blend; TestSmallSampleSummary runs it at its defaults.
@mock.patch.multiple(at, SMALL_SAMPLE_LINES=0, SMALL_SAMPLE_SHARE=0)
class TestPerSource(unittest.TestCase):
    """Each source's tokens belong to its own agents' commits and nobody else's."""

    @staticmethod
    def entry(output, model="claude-opus-5"):
        return {"turns": 1, "models": {model: {"unrecorded": {
            "turns": 1, "input": 0, "output": output, "cache_read": 0, "cache_write": 0}}}}

    @staticmethod
    def row(index, date, agent, lines):
        return {"index": index, "date": date, "agent": agent, "lines": {"Swift": [lines, 0, 0, 0, 0, 0]}}

    @staticmethod
    def figures(archive, results):
        return an.commit_figures(an.attribute_tokens(archive, results), archive)

    def split(self, archive, results):
        """Each attributed commit's tokens."""
        return {index: f["tokens"] for index, f in self.figures(archive, results).items()}

    def kinds(self, archive, results):
        """Each attributed commit's kind."""
        return {index: f["token_kind"] for index, f in self.figures(archive, results).items()}

    def probe(self):
        # The case that exposed the bug: a Claude and a Cursor commit on a
        # measured day, and a Devin commit on a day with no logs.
        archive = {"2026-09-01": {"claude-code": self.entry(1000)}}
        results = [self.row(0, "2026-09-01", "Claude Opus 5", 50),
                   self.row(1, "2026-09-01", "Cursor", 50),
                   self.row(2, "2026-08-01", "Devin", 50)]
        return archive, results

    def test_commits_by_agents_without_logs_are_counted_and_named(self):
        t = an.token_summary(*self.probe())
        self.assertEqual((t["unmeasured_agent_commits"], t["unmeasured_agents"]), (2, ["Cursor", "Devin"]))

    def test_output_per_line_is_built_on_the_same_lines_as_the_ratio(self):
        # On a measured day, a human commit and a Cursor commit (no logs read)
        # changed lines no measured agent's tokens paid for, and Gemini CLI's
        # tokens land on no commit here (none credits Gemini, so it has no
        # rate): none of them may move the figure.
        archive = {"2026-09-01": {"claude-code": self.entry(1000),
                                  "gemini": self.entry(700, model="gemini-2.5-pro")}}
        results = [self.row(0, "2026-09-01", "Claude Opus 5", 60),
                   self.row(1, "2026-09-01", None, 50),
                   self.row(2, "2026-09-01", "Cursor", 40)]
        t = an.token_summary(archive, results)
        # Claude's 1,000 output over its own 60 lines is 16.7, rounded to 17.
        # All output over all lines would be 11; either filter alone, 7 or 28.
        self.assertEqual(t["output_per_line"], 17)

    def test_a_known_source_with_no_logs_is_named_once_by_its_label(self):
        results = [self.row(0, "2026-09-01", "Claude Opus 5", 50),
                   self.row(1, "2026-09-02", "Claude Opus 4.6", 5),
                   self.row(2, "2026-09-02", an.MISC, 0),
                   self.row(3, "2026-09-02", None, 9)]
        t = an.token_summary({}, results)
        self.assertEqual((t["unmeasured_agent_commits"], t["unmeasured_agents"]), (2, ["Claude Code"]))

    def test_a_source_whose_logs_cover_none_of_its_commits_leaves_them_unmeasured(self):
        # Claude Code has a record, but only for a day without a Claude
        # commit, so it has no rate to estimate the Claude commit's day at.
        archive = {"2026-08-10": {"claude-code": self.entry(100)}}
        results = [self.row(0, "2026-08-01", "Claude Opus 5", 10), self.row(1, "2026-08-10", None, 5)]
        t = an.token_summary(archive, results)
        self.assertEqual(self.split(archive, results), {})
        self.assertEqual((t["unmeasured_agent_commits"], t["unmeasured_agents"]), (1, ["Claude Code"]))

    def test_a_source_whose_records_hold_no_tokens_leaves_its_commits_unmeasured(self):
        # Archives written before the readers dropped zero-usage turns hold
        # Claude Code records of "<synthetic>" turns only. Such a record
        # measured nothing: the source is not listed, and its commits are
        # unmeasured rather than measured at zero.
        archive = {"2026-01-01": {"claude-code": self.entry(0, model="<synthetic>")}}
        results = [self.row(0, "2026-01-01", "Claude Opus 5", 10), self.row(1, "2026-01-02", "Claude Opus 5", 10)]
        t = an.token_summary(archive, results)
        self.assertEqual((t["sources"], t["per_day"], t["measured_days"], t["coverage_start"]), ([], [], 0, None))
        self.assertEqual(self.figures(archive, results), {})
        self.assertEqual((t["unmeasured_agent_commits"], t["unmeasured_agents"]), (2, ["Claude Code"]))
        self.assertEqual(t["ratio"], 0.0)

    def test_a_day_whose_record_holds_no_tokens_is_estimated_like_a_day_without_one(self):
        archive = {"2026-01-01": {"claude-code": self.entry(1000)},
                   "2026-01-02": {"claude-code": self.entry(0, model="<synthetic>"), "codex": self.entry(0)}}
        results = [self.row(0, "2026-01-01", "Claude Opus 5", 10), self.row(1, "2026-01-02", "Claude Opus 5", 5)]
        t = an.token_summary(archive, results)
        self.assertEqual(t["per_day"], [["2026-01-01", 1000, "m"], ["2026-01-02", 500, "e"]])
        self.assertEqual((t["measured_days"], [s["key"] for s in t["sources"]]), (1, ["claude-code"]))
        self.assertEqual(t["sources"][0]["measured_days"], 1)
        self.assertEqual(self.kinds(archive, results), {0: "m", 1: "e"})

    def test_the_ratio_counts_only_the_sources_own_lines(self):
        self.assertEqual(an.token_summary(*self.probe())["ratio"], 20.0)   # not 1,000 over 100 lines

    def test_other_agents_commits_get_none_of_its_tokens(self):
        archive, results = self.probe()
        self.assertEqual(self.split(archive, results), {0: 1000})

    def test_an_agent_without_logs_is_not_estimated_at_another_agents_ratio(self):
        t = an.token_summary(*self.probe())
        self.assertEqual(t["per_day"], [["2026-09-01", 1000, "m"]])
        self.assertEqual(t["estimated_total"], 0)

    def test_a_source_is_summarised_on_its_own(self):
        archive, results = self.probe()
        archive["2026-09-01"]["claude-code"]["models"]["claude-fable-5-1"] = {"unrecorded": {
            "turns": 1, "input": 0, "output": 10, "cache_read": 0, "cache_write": 0}}
        t = an.token_summary(archive, results)
        self.assertEqual(t["sources"], [{
            "key": "claude-code", "label": "Claude Code", "measured_total": 1010, "measured_days": 1,
            "estimated_total": 0, "ratio": 20.2, "coverage_start": "2026-09-01",
            "top_model": "claude-opus-5", "per_day": [["2026-09-01", 1010, "m"]]}])

    def test_each_commit_takes_the_kind_of_its_own_sources_day(self):
        fake = types.SimpleNamespace(KEY="fake", LABEL="Fake", AGENT=re.compile(r"^Cursor\b"))
        archive = {"2026-08-01": {"fake": self.entry(300)},
                   "2026-09-01": {"claude-code": self.entry(1000), "fake": self.entry(300)}}
        results = [self.row(0, "2026-08-01", "Claude Opus 5", 50),    # estimated for Claude Code
                   self.row(1, "2026-08-01", "Cursor", 10),           # measured for the other source
                   self.row(2, "2026-09-01", "Claude Opus 5", 50),
                   self.row(3, "2026-09-01", "Cursor", 10),
                   self.row(4, "2026-09-01", None, 10)]
        with mock.patch.object(src, "SOURCES", src.SOURCES + (fake,)):
            t = an.token_summary(archive, results)
            kinds = self.kinds(archive, results)
            split = self.split(archive, results)
        self.assertEqual(t["per_day"][0], ["2026-08-01", 1300, "e"])      # the day's total is an estimate
        self.assertEqual(kinds, {0: "e", 1: "m", 2: "m", 3: "m"})
        self.assertEqual(split, {0: 1000, 1: 300, 2: 1000, 3: 300})

    def test_two_sources_on_one_day_each_split_across_their_own_commits(self):
        fake = types.SimpleNamespace(KEY="fake", LABEL="Fake", AGENT=re.compile(r"^Cursor\b"))
        archive = {"2026-09-01": {"claude-code": self.entry(1000), "fake": self.entry(300)}}
        results = [self.row(0, "2026-09-01", "Claude Opus 5", 50),
                   self.row(1, "2026-09-01", "Cursor", 10),
                   self.row(2, "2026-09-01", "Cursor", 20)]
        with mock.patch.object(src, "SOURCES", src.SOURCES + (fake,)):
            t = an.token_summary(archive, results)
            split = self.split(archive, results)
        self.assertEqual(split, {0: 1000, 1: 100, 2: 200})
        self.assertEqual([(s["key"], s["ratio"]) for s in t["sources"]], [("claude-code", 20.0), ("fake", 10.0)])
        self.assertEqual(t["per_day"], [["2026-09-01", 1300, "m"]])
        self.assertAlmostEqual(t["ratio"], 1300 / 80)

    def test_a_day_with_any_estimated_share_is_an_estimate(self):
        archive = {"2026-08-01": {"future-agent": self.entry(300)},
                   "2026-09-01": {"claude-code": self.entry(1000)}}
        results = [self.row(0, "2026-08-01", "Claude Opus 5", 50),
                   self.row(1, "2026-09-01", "Claude Opus 5", 50)]
        t = an.token_summary(archive, results)
        # Claude Code's 1,000 estimated tokens plus the other source's 300 measured ones.
        self.assertEqual(t["per_day"], [["2026-08-01", 1300, "e"], ["2026-09-01", 1000, "m"]])

    def test_a_source_this_version_does_not_know_is_measured_but_lands_on_no_commit(self):
        archive = {"2026-09-01": {"claude-code": self.entry(1000), "future-agent": self.entry(300)}}
        results = [self.row(0, "2026-09-01", "Claude Opus 5", 50)]
        t = an.token_summary(archive, results)
        self.assertEqual(t["measured_total"], 1300)
        self.assertEqual([(s["key"], s["label"], s["ratio"]) for s in t["sources"]],
                         [("claude-code", "Claude Code", 20.0), ("future-agent", "future-agent", 0.0)])
        # The blended ratio leaves out the tokens of a source whose work lands
        # on no lines, so it stays Claude Code's 1,000 over its 50 lines.
        self.assertEqual(t["ratio"], 20.0)
        self.assertEqual(self.split(archive, results), {0: 1000})

    def test_a_sources_days_nobody_measured_are_the_sums_of_its_agents_own_estimates(self):
        # Sonnet 5.5 was given its 1,200 over 100 lines, 12 a line, and Opus 5.5 its 900 over 50, 18 a line. The
        # source's ratio is still 2,100 over 150 lines, 14, which would have put the day nobody measured at 280.
        archive = claude_archive({DAY: ([(SONNET, "high", 1200), (OPUS, "high", 900)], {})})
        results = [commit_result(0, DAY, "Claude Sonnet 5.5", 100), commit_result(1, DAY, "Claude Opus 5.5", 50),
                   commit_result(2, EARLIER, "Claude Sonnet 5.5", 10), commit_result(3, EARLIER, "Claude Opus 5.5", 10)]
        t = an.token_summary(archive, results)
        source = t["sources"][0]
        self.assertEqual((source["ratio"], source["estimated_total"]), (14.0, 300))
        self.assertEqual(source["per_day"], [[EARLIER, 300, "e"], [DAY, 2100, "m"]])
        self.assertEqual((t["estimated_total"], t["per_day"]), (300, [[EARLIER, 300, "e"], [DAY, 2100, "m"]]))
        self.assertEqual(self.split(archive, results), {0: 1200, 1: 900, 2: 120, 3: 180})

    def test_a_source_whose_tokens_all_landed_elsewhere_estimates_at_its_ratio(self):
        # All 900 tokens of the measured day are tied to a commit with no trailer; the agent's own commit there changed
        # 30 lines and is given nothing. The ratio, 900 over 30, still prices the day nobody measured: 10 lines, 300.
        archive = claude_archive({DAY: ([(SONNET, "high", 900)], {HASH_A: [(SONNET, "high", 900)]})})
        results = [commit_result(0, DAY, None, 40, HASH_A), commit_result(1, DAY, "Claude Sonnet 5.5", 30),
                   commit_result(2, EARLIER, "Claude Sonnet 5.5", 10)]
        t = an.token_summary(archive, results)
        self.assertEqual((t["sources"][0]["ratio"], t["estimated_total"]), (30.0, 300))
        self.assertEqual({i: (f["tokens"], f["token_kind"]) for i, f in self.figures(archive, results).items()},
                         {0: (900, "m"), 2: (300, "e")})

    def test_an_estimate_that_rounds_to_nothing_leaves_its_day_out(self):
        # 1 token over 100 lines is 0.01 a line: the 10 lines of the day nobody measured are 0.1 of a token.
        archive = claude_archive({DAY: ([(SONNET, "high", 1)], {})})
        results = [commit_result(0, DAY, "Claude Sonnet 5.5", 100), commit_result(1, EARLIER, "Claude Sonnet 5.5", 10)]
        t = an.token_summary(archive, results)
        self.assertEqual((t["sources"][0]["per_day"], t["estimated_total"]), ([[DAY, 1, "m"]], 0))


def a_review_archive():
    """Two days of Claude Code: the first a record converted from version 2
    (unrecorded, 1,000 tokens, 400 of them cache writes), the second recorded
    at "high" (3,000 tokens, 600 of them cache writes: 200 kept five minutes
    and 400 an hour)."""
    days = {}
    tu.record(days, "2026-08-05", "claude-opus-5",
              {"input": 100, "output": 200, "cache_read": 300, "cache_write": 400})
    tu.record(days, "2026-08-06", "claude-opus-5",
              {"input": 500, "output": 900, "cache_read": 1000, "cache_write": 600, "write_5m": 200, "write_1h": 400},
              effort="high")
    return {date: {"claude-code": record} for date, record in days.items()}


class TestReview(unittest.TestCase):
    ARCHIVE = a_review_archive()
    PREVIOUS = {"measured_total": 4000, "cost_usd": 12.5, "lifetime_cost_usd": 20.0, "unpriced_tokens": 7}

    def test_rows(self):
        tokens = an.token_summary(self.ARCHIVE, [])
        rows = dict(an.review_rows(self.PREVIOUS, tokens, self.ARCHIVE, kept="token_usage.v2.json"))
        self.assertEqual(rows["archive"],
                         "2 days, 4,000 tokens (unchanged); the version 2 archive is kept as token_usage.v2.json")
        self.assertEqual(rows["effort"], "recorded for 1 of 2 days, 75.0% of tokens")
        self.assertEqual(rows["writes"], "cache lifetime recorded for 60.0% of cache-write tokens")
        self.assertEqual(rows["measured"], f"$12.50 -> ${tokens['cost_usd']:,.2f}")
        self.assertEqual(rows["lifetime"], f"$20.00 -> ${tokens['lifetime_cost_usd']:,.2f}")
        self.assertEqual(rows["unpriced"], "7 -> 0 tokens")
        self.assertEqual(rows["estimated"], "0 -> 0 tokens")             # the old block has no estimated_total
        self.assertEqual(list(rows), ["archive", "effort", "writes", "estimated", "measured", "lifetime", "unpriced"])
        self.assertGreater(tokens["cost_usd"], 0)       # the new figure is a price, not a placeholder

    def test_the_commits_tied_to_their_sessions_follow_the_writes(self):
        tokens = an.token_summary(self.ARCHIVE, [])
        for tied_commits, tied_tokens, text in (
                (1234, 5_678_900, "1,234 tied to their sessions, 5,678,900 tokens"),
                (1, 2300, "1 tied to its session, 2,300 tokens")):
            with self.subTest(tied_commits=tied_commits):
                rows = an.review_rows(self.PREVIOUS, dict(tokens, tied_commits=tied_commits, tied_tokens=tied_tokens),
                                      self.ARCHIVE)
                self.assertEqual([label for label, _ in rows],
                                 ["archive", "effort", "writes", "commits", "estimated", "measured", "lifetime",
                                  "unpriced"])
                self.assertEqual(dict(rows)["commits"], text)

    def test_estimated_tokens_no_price_covers_end_the_unpriced_row(self):
        tokens = an.token_summary(self.ARCHIVE, [])
        rows = dict(an.review_rows(self.PREVIOUS, dict(tokens, unpriced_estimated_tokens=1_234_567), self.ARCHIVE))
        self.assertEqual(rows["unpriced"], "7 -> 0 tokens, and 1,234,567 estimated")
        self.assertEqual(tokens["unpriced_estimated_tokens"], 0)                     # none in the archive itself
        self.assertEqual(dict(an.review_rows(self.PREVIOUS, tokens, self.ARCHIVE))["unpriced"], "7 -> 0 tokens")

    def test_an_estimate_for_a_model_no_price_covers_is_reviewed_as_unpriced(self):
        # Sonnet 3.7's commit of 2026-08-06 is given that day's 1,200 tokens, so its 20 lines of 2026-08-01, a day
        # nobody measured, are estimated at its own rate, 120 a line, under claude-3-7-sonnet, which the price table
        # does not know: 2,400 estimated tokens no price covers, beside the 1,200 measured ones.
        records = {}
        tu.record(records, "2026-08-06", "claude-3-7-sonnet-20250219",
                  {"input": 200, "output": 400, "cache_read": 600, "cache_write": 0})
        archive = {date: {"claude-code": record} for date, record in records.items()}
        results = [commit_result(0, "2026-08-06", "Claude Sonnet 3.7", 10),
                   commit_result(1, "2026-08-01", "Claude Sonnet 3.7", 20)]
        tokens = an.token_summary(archive, results)
        self.assertEqual((tokens["estimated_total"], tokens["unpriced_estimated_tokens"]), (2400, 2400))
        self.assertEqual(dict(an.review_rows(self.PREVIOUS, tokens, archive))["unpriced"],
                         "7 -> 1,200 tokens, and 2,400 estimated")

    def test_the_estimate_is_shown_before_and_after(self):
        tokens = dict(an.token_summary(self.ARCHIVE, []), estimated_total=7_654_321)
        for previous, text in ((dict(self.PREVIOUS, estimated_total=1_234_567), "1,234,567 -> 7,654,321 tokens"),
                               (self.PREVIOUS, "0 -> 7,654,321 tokens"),
                               (dict(self.PREVIOUS, estimated_total="1234567"), "0 -> 7,654,321 tokens")):
            with self.subTest(previous=previous.get("estimated_total")):
                self.assertEqual(dict(an.review_rows(previous, tokens, self.ARCHIVE))["estimated"], text)

    def test_the_estimate_follows_the_commits_tied_and_comes_before_the_costs(self):
        tokens = dict(an.token_summary(self.ARCHIVE, []), tied_commits=2, tied_tokens=300)
        labels = [label for label, _ in an.review_rows(self.PREVIOUS, tokens, self.ARCHIVE)]
        self.assertEqual(labels.index("estimated"), labels.index("commits") + 1)
        self.assertEqual(labels.index("measured"), labels.index("estimated") + 1)

    def test_no_commit_tied_is_no_commits_row(self):
        tokens = an.token_summary(self.ARCHIVE, [])
        self.assertEqual((tokens["tied_commits"], tokens["tied_tokens"]), (0, 0))      # the archive holds no tie
        self.assertNotIn("commits", dict(an.review_rows(self.PREVIOUS, tokens, self.ARCHIVE)))

    def test_a_tie_the_archive_holds_is_reviewed(self):
        # The second day's 3,000 tokens: 1,200 of them tied to the one commit, made that day by Claude Opus 5.
        records = {date: copy.deepcopy(day["claude-code"]) for date, day in self.ARCHIVE.items()}
        tu.record_commit(records, "2026-08-06", HASH_A, None, "claude-opus-5",
                         {"input": 200, "output": 400, "cache_read": 600, "cache_write": 0}, effort="high")
        archive = {date: {"claude-code": record} for date, record in records.items()}
        results = [commit_result(0, "2026-08-06", "Claude Opus 5", 10, HASH_A)]
        rows = dict(an.review_rows(self.PREVIOUS, an.token_summary(archive, results), archive))
        self.assertEqual(rows["commits"], "1 tied to its session, 1,200 tokens")

    def test_a_changed_total_is_shown_and_no_kept_copy_is_not_mentioned(self):
        rows = dict(an.review_rows(dict(self.PREVIOUS, measured_total=3900),
                                   an.token_summary(self.ARCHIVE, []), self.ARCHIVE))
        self.assertEqual(rows["archive"], "2 days, 4,000 tokens (was 3,900)")

    def test_dollars_and_counts_are_grouped_by_thousands(self):
        previous = {"measured_total": 4200, "cost_usd": 41203.11, "lifetime_cost_usd": 50912.40,
                    "unpriced_tokens": 1234567}
        tokens = dict(an.token_summary(self.ARCHIVE, []), measured_total=4200, measured_days=40,
                      cost_usd=31406.774, lifetime_cost_usd=38811.02, unpriced_tokens=0)
        rows = dict(an.review_rows(previous, tokens, self.ARCHIVE))
        self.assertEqual(rows["archive"], "40 days, 4,200 tokens (unchanged)")
        self.assertEqual(rows["measured"], "$41,203.11 -> $31,406.77")
        self.assertEqual(rows["lifetime"], "$50,912.40 -> $38,811.02")
        self.assertEqual(rows["unpriced"], "1,234,567 -> 0 tokens")

    def test_an_archive_with_nothing_recorded_says_so_without_dividing_by_zero(self):
        rows = dict(an.review_rows(self.PREVIOUS, an.token_summary({}, []), {}))
        self.assertEqual(rows["archive"], "0 days, 0 tokens (was 4,000)")
        self.assertEqual(rows["effort"], "recorded for 0 of 0 days, 0.0% of tokens")
        self.assertEqual(rows["writes"], "no cache writes")

    def test_one_day_is_not_plural(self):
        archive = {"2026-08-06": self.ARCHIVE["2026-08-06"]}
        rows = dict(an.review_rows(self.PREVIOUS, an.token_summary(archive, []), archive))
        self.assertTrue(rows["archive"].startswith("1 day, 3,000 tokens"), rows["archive"])
        self.assertEqual(rows["effort"], "recorded for 1 of 1 day, 100.0% of tokens")

    def test_a_record_without_tokens_is_not_a_day(self):
        # token_summary leaves such a record out of measured_days, so the
        # review's "of Y days" must too, or X could exceed Y.
        archive = dict(self.ARCHIVE)
        empty = {}
        tu.record(empty, "2026-08-07", "claude-opus-5", tu.empty_counts(), effort="high")
        archive["2026-08-07"] = {"claude-code": empty["2026-08-07"]}
        tokens = an.token_summary(archive, [])
        self.assertEqual(tokens["measured_days"], 2)
        self.assertEqual(dict(an.review_rows(self.PREVIOUS, tokens, archive))["effort"],
                         "recorded for 1 of 2 days, 75.0% of tokens")

    def test_lifetimes_count_over_every_source_and_model(self):
        archive = dict(self.ARCHIVE)
        more = {}
        tu.record(more, "2026-08-06", "gpt-5", {"input": 0, "output": 0, "cache_read": 0, "cache_write": 1000})
        archive["2026-08-06"] = dict(archive["2026-08-06"], codex=more["2026-08-06"])
        rows = dict(an.review_rows(self.PREVIOUS, an.token_summary(archive, []), archive))
        # 600 of 2,000 cache-write tokens have a lifetime; the other source's
        # 1,000 tokens, on a day that already has an effort, are unrecorded.
        self.assertEqual(rows["writes"], "cache lifetime recorded for 30.0% of cache-write tokens")
        self.assertEqual(rows["effort"], "recorded for 1 of 2 days, 60.0% of tokens")

    def test_figures_that_are_not_numbers_read_as_zero(self):
        tokens = an.token_summary(self.ARCHIVE, [])
        for previous in ({}, {"measured_total": "4000", "cost_usd": None, "lifetime_cost_usd": [], "unpriced_tokens": True},
                         {"measured_total": float("nan"), "cost_usd": float("inf"), "unpriced_tokens": {}}):
            with self.subTest(previous=previous):
                rows = dict(an.review_rows(previous, tokens, self.ARCHIVE))
                self.assertEqual(rows["archive"], "2 days, 4,000 tokens (was 0)")
                self.assertEqual(rows["measured"], f"$0.00 -> ${tokens['cost_usd']:,.2f}")
                self.assertEqual(rows["lifetime"], f"$0.00 -> ${tokens['lifetime_cost_usd']:,.2f}")
                self.assertEqual(rows["unpriced"], "0 -> 0 tokens")

    def test_previous_tokens_of_a_missing_or_broken_output_is_none(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(an.previous_tokens(os.path.join(d, "absent.json")))
            self.assertIsNone(an.previous_tokens(d))                       # a directory
            for name, text in (("empty", ""), ("truncated", "{"), ("a list", "[]"), ("a string", '"x"'),
                               ("no tokens", '{"summary": {}}'), ("no summary", "{}"),
                               ("summary not a dict", '{"summary": []}'), ("tokens not a dict", '{"summary": {"tokens": 5}}'),
                               ("tokens a list", '{"summary": {"tokens": []}}'), ("null", "null")):
                with self.subTest(name):
                    path = os.path.join(d, name.replace(" ", "-") + ".json")
                    with open(path, "w") as f:
                        f.write(text)
                    self.assertIsNone(an.previous_tokens(path))
            with open(os.path.join(d, "bytes.json"), "wb") as f:
                f.write(b"\xff\xfe\x00{")
            self.assertIsNone(an.previous_tokens(os.path.join(d, "bytes.json")))
            with open(os.path.join(d, "deep.json"), "w") as f:
                f.write("[" * 200_000)                          # nested past what the parser will follow
            self.assertIsNone(an.previous_tokens(os.path.join(d, "deep.json")))

    def test_previous_tokens_of_a_good_output_is_its_tokens_block(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "full_commit_data.json")
            with open(path, "w") as f:
                json.dump({"commits": [], "summary": {"tokens": self.PREVIOUS}}, f)
            self.assertEqual(an.previous_tokens(path), self.PREVIOUS)

    def test_the_summary_carries_the_method(self):
        self.assertEqual(an.METHOD, 3)
        self.assertEqual(an.token_summary({}, [])["method"], 3)
        self.assertEqual(an.token_summary(self.ARCHIVE, [])["method"], 3)

    def test_a_review_is_due_for_an_older_method_with_tokens_on_either_side(self):
        measured, none = {"measured_total": 4000}, {"measured_total": 0}
        for name, previous, tokens, due in (
                ("method absent reads as 1", measured, measured, True),
                ("method 1", dict(measured, method=1), measured, True),
                ("method 2", dict(measured, method=2), measured, True),
                ("tokens only now", dict(none, method=1), measured, True),
                ("tokens only before", dict(measured, method=1), none, True),
                ("none on either side", dict(none, method=1), none, False),
                ("figures missing, none now", {}, none, False),
                ("same method", dict(measured, method=3), measured, False),
                ("a newer method", dict(measured, method=4), measured, False),
                ("no previous output", None, measured, False),
                ("method not a number reads as 1", dict(measured, method="two"), measured, True),
                ("measured_total not a number, tokens now", {"measured_total": "x"}, measured, True)):
            with self.subTest(name):
                self.assertEqual(an.review_due(previous, tokens), due)

    def test_the_newest_kept_archive_is_found_by_the_name_a_save_gives_it(self):
        with tempfile.TemporaryDirectory() as d:
            archive = os.path.join(d, "token_usage.json")
            self.assertIsNone(an.kept_archive(archive))
            self.assertIsNone(an.kept_archive(os.path.join(d, "absent", "token_usage.json")))
            for name in ("token_usage.json", "token_usage.v2.json.bak", "token_usage.vX.json", "other.v9.json",
                         "token_usage.v2.txt", "xtoken_usage.v8.json"):
                open(os.path.join(d, name), "w").close()
            self.assertIsNone(an.kept_archive(archive))
            for version in (1, 10, 2):
                open(tu.kept_copy(archive, version), "w").close()
            # 10 beats 2 as a number, not as text.
            self.assertEqual(an.kept_archive(archive), "token_usage.v10.json")


@unittest.skipUnless(HAVE_CLOC, "cloc not installed")
class TestReviewOnRun(unittest.TestCase):
    """analyse() reads the output it is about to replace, and says what the
    new method changed once."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = os.path.realpath(self.tmp.name)
        self.repo = os.path.join(root, "MyApp")
        os.makedirs(self.repo)
        fx.make_repo(self.repo)
        self.ws = os.path.join(root, "MyApp-stats")
        os.makedirs(self.ws)
        self.out = os.path.join(self.ws, "full_commit_data.json")
        self.cache = os.path.join(root, "cache.json")
        self.archive = os.path.join(self.ws, "token_usage.json")

    def tearDown(self):
        self.tmp.cleanup()

    def run_analyse(self):
        report = Recorder()
        data = an.analyse(self.repo, self.out, self.cache, self.archive, report=report)
        return data, report.of("review")

    def old_output(self, **changes):
        """The output on disk, as a release before the method was written it,
        its tokens block changed by `changes`."""
        with open(self.out) as f:
            data = json.load(f)
        tokens = data["summary"]["tokens"]
        del tokens["method"]
        tokens.update(changes)
        with open(self.out, "w") as f:
            json.dump(data, f)

    def test_the_first_run_over_an_older_output_reviews_once(self):
        tu.save(self.archive, a_review_archive())
        data, reviews = self.run_analyse()
        self.assertEqual((data["summary"]["tokens"]["method"], reviews), (3, []))     # no output before this one
        self.old_output(cost_usd=1.5, measured_total=3900, estimated_total=12_345)
        open(tu.kept_copy(self.archive, 2), "w").close()
        data, reviews = self.run_analyse()
        self.assertEqual(len(reviews), 1)
        title, rows = reviews[0]
        self.assertEqual(title, "Token review (method 1 -> 3)")
        rows = dict(rows)
        self.assertEqual(rows["archive"],
                         "2 days, 4,000 tokens (was 3,900); the version 2 archive is kept as token_usage.v2.json")
        # The fixture's one Claude commit was made on a day the archive does not hold: Claude Code has no rate.
        self.assertEqual(rows["estimated"], "12,345 -> 0 tokens")
        self.assertEqual(rows["measured"], f"$1.50 -> ${data['summary']['tokens']['cost_usd']:,.2f}")
        self.assertEqual(data["summary"]["tokens"]["method"], 3)
        self.assertEqual(self.run_analyse()[1], [])                                  # the output now says method 3

    def test_an_output_written_under_method_2_is_reviewed_as_method_2(self):
        tu.save(self.archive, a_review_archive())
        self.run_analyse()
        self.old_output(method=2)
        reviews = self.run_analyse()[1]
        self.assertEqual([title for title, _ in reviews], ["Token review (method 2 -> 3)"])
        self.assertEqual(self.run_analyse()[1], [])

    def test_no_tokens_on_either_side_is_no_review(self):
        self.run_analyse()
        self.old_output()
        self.assertEqual(self.run_analyse()[1], [])

    def test_tokens_that_vanished_still_get_a_review(self):
        tu.save(self.archive, a_review_archive())
        self.run_analyse()
        self.old_output()
        os.remove(self.archive)
        reviews = self.run_analyse()[1]
        self.assertEqual(len(reviews), 1)
        self.assertEqual(dict(reviews[0][1])["archive"], "0 days, 0 tokens (was 4,000)")

    def test_an_output_that_cannot_be_read_is_no_review_and_no_failure(self):
        tu.save(self.archive, a_review_archive())
        self.run_analyse()
        for name, text in (("empty", ""), ("truncated", "{"), ("a list", "[]"),
                           ("tokens a list", '{"summary": {"tokens": []}}')):
            with self.subTest(name):
                with open(self.out, "w") as f:
                    f.write(text)
                data, reviews = self.run_analyse()
                self.assertEqual((data["summary"]["tokens"]["method"], reviews), (3, []))

    def test_figures_stored_as_text_in_an_older_output_do_not_stop_the_run(self):
        tu.save(self.archive, a_review_archive())
        self.run_analyse()
        self.old_output(measured_total="4000", cost_usd="1.5", lifetime_cost_usd=None, unpriced_tokens=[])
        reviews = self.run_analyse()[1]
        self.assertEqual(len(reviews), 1)
        self.assertEqual(dict(reviews[0][1])["archive"], "2 days, 4,000 tokens (was 0)")
