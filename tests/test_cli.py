import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import warnings
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from clocwork import cli, paths, sources, tokens
from clocwork.sources import codex, gemini
from tests import agent_logs, repo_fixture as fx
from tests.test_sources import turn, write_transcripts
from tests.test_token_usage import DAMAGED_ARCHIVES

HAVE_CLOC = shutil.which("cloc") is not None
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class TestParseArgs(unittest.TestCase):
    def test_bare_is_run(self):
        a = cli.parse_args([])
        self.assertEqual((a.command, a.repo), ("run", None))

    def test_path_first_is_run_with_repo(self):
        a = cli.parse_args(["/tmp/x", "--no-open"])
        self.assertEqual((a.command, a.repo, a.no_open), ("run", "/tmp/x", True))

    def test_subcommands(self):
        self.assertEqual(cli.parse_args(["tokens", "/tmp/x"]).command, "tokens")
        self.assertEqual(cli.parse_args(["tokens", "/tmp/x"]).repo, "/tmp/x")
        a = cli.parse_args(["render", "-o", "/ws"])
        self.assertEqual((a.command, a.output, a.repo), ("render", "/ws", None))

    def test_render_requires_a_workspace(self):
        with self.assertRaises(SystemExit):
            with redirect_stderr(io.StringIO()):
                cli.parse_args(["render"])

    def test_tokens_rejects_the_page_options_it_would_ignore(self):
        for flag in (["--no-open"], ["--locale", "en-SE"], ["--config", "x.toml"]):
            with self.subTest(flag=flag):
                with self.assertRaises(SystemExit):
                    with redirect_stderr(io.StringIO()):
                        cli.parse_args(["tokens", "/tmp/x"] + flag)

    def test_options(self):
        a = cli.parse_args(["--branch", "dev", "--max-commits", "5", "--cache-dir", "/c",
                            "--config", "/f.toml", "--locale", "en-SE", "-q"])
        self.assertEqual((a.branch, a.max_commits, a.cache_dir, a.config, a.locale, a.quiet),
                         ("dev", 5, "/c", "/f.toml", "en-SE", True))

    def test_negative_max_commits_is_rejected(self):
        with self.assertRaises(SystemExit):
            with redirect_stderr(io.StringIO()):
                cli.parse_args(["--max-commits", "-1"])

    def test_jobs(self):
        self.assertEqual(cli.parse_args(["-j", "3"]).jobs, 3)
        self.assertEqual(cli.parse_args(["--jobs", "8"]).jobs, 8)
        self.assertIsNone(cli.parse_args([]).jobs)       # resolved to the core count at run time, not in --help
        for bad in ("0", "-2", "x"):
            with self.subTest(bad=bad):
                with self.assertRaises(SystemExit):
                    with redirect_stderr(io.StringIO()):
                        cli.parse_args(["--jobs", bad])

    def test_help_speaks_of_agent_logs(self):
        parser = cli.build_parser()
        subs = next(a for a in parser._actions if a.choices).choices
        text = parser.format_help() + "".join(sub.format_help() for sub in subs.values())
        self.assertIn("archive agent token logs only", text)
        self.assertIn("skip the agent log scan", text)
        self.assertNotIn("transcript", text)

    def test_run_only_options_default_on_other_commands(self):
        a = cli.parse_args(["render", "-o", "/ws"])
        self.assertEqual((a.branch, a.max_commits, a.no_tokens, a.cache_dir, a.jobs),
                         (None, None, False, None, None))


class TestWorktreeSessions(unittest.TestCase):
    """`clocwork tokens` reads the sessions of the repository's worktrees,
    including one removed after a run saw it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.realpath(self.tmp.name)
        self.repo = os.path.join(self.root, "MyApp")
        os.makedirs(self.repo)
        for args in (["init", "-q"], ["-c", "user.name=t", "-c", "user.email=t@example.com",
                                      "commit", "-q", "--allow-empty", "-m", "init"]):
            subprocess.run(["git"] + args, cwd=self.repo, check=True, capture_output=True)
        self.wt = os.path.join(self.root, "MyApp-feature")
        subprocess.run(["git", "worktree", "add", "-q", "-b", "feature", self.wt], cwd=self.repo, check=True, capture_output=True)
        self.projects = os.path.join(self.root, "projects")
        self.homes = {s.KEY: [] for s in sources.SOURCES}
        self.homes["claude-code"] = [self.projects]

    def tearDown(self):
        self.tmp.cleanup()

    def transcript(self, path, msg_id, date):
        from clocwork.paths import claude_project_dir
        folder = os.path.join(self.projects, claude_project_dir(path))
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, msg_id + ".jsonl"), "w") as f:
            f.write(json.dumps({"type": "assistant", "timestamp": date + "T12:00:00Z", "message": {
                "id": msg_id, "model": "claude-opus-5",
                "usage": {"input_tokens": 1, "output_tokens": 10, "cache_read_input_tokens": 0,
                          "cache_creation_input_tokens": 0}}}) + "\n")

    def archive(self):
        return tokens.load(os.path.join(self.root, "MyApp-stats", "token_usage.json"))

    def run_tokens(self):
        with redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["tokens", self.repo, "-q"], homes=self.homes), 0)

    def test_a_worktree_s_sessions_count_while_it_is_the_repository_s(self):
        from datetime import datetime, timedelta, timezone
        today = datetime.now(timezone.utc).date()
        day = lambda n: (today + timedelta(days=n)).isoformat()
        self.transcript(self.repo, "m1", "2026-08-06")      # the repository's own folder: any day
        self.transcript(self.wt, "m2", day(0))
        self.run_tokens()
        self.assertEqual(sorted(self.archive()), ["2026-08-06", day(0)])
        subprocess.run(["git", "worktree", "remove", self.wt], cwd=self.repo, check=True, capture_output=True)
        self.transcript(self.wt, "m3", day(0))     # written before the removal, first read now
        # Two days on, not one: a run that crosses UTC midnight closes the
        # path on the next day, which still counts.
        self.transcript(self.wt, "m4", day(2))     # the path is no longer the repository's
        self.run_tokens()
        archive = self.archive()
        self.assertEqual(sorted(archive), ["2026-08-06", day(0)])
        self.assertEqual(archive[day(0)]["claude-code"]["turns"], 2)

    def test_a_run_without_tokens_still_remembers_the_worktree(self):
        from datetime import datetime, timezone
        today = datetime.now(timezone.utc).date().isoformat()
        with mock.patch.object(cli.cloc, "require_cloc"), \
                mock.patch.object(cli.analyse, "analyse", side_effect=cli.analyse.NoCommits("stop here")), \
                redirect_stderr(io.StringIO()):
            cli.main([self.repo, "--no-tokens", "--no-open", "-q"], homes=self.homes)
        subprocess.run(["git", "worktree", "remove", self.wt], cwd=self.repo, check=True, capture_output=True)
        self.transcript(self.wt, "m1", today)     # a session in the worktree, read only after its removal
        self.run_tokens()
        self.assertEqual(sorted(self.archive()), [today])


@unittest.skipUnless(HAVE_CLOC, "cloc not installed")
class TestEndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.realpath(self.tmp.name)
        self.repo = os.path.join(self.root, "poly")
        os.makedirs(self.repo)
        fx.make_polyglot_repo(self.repo)
        self.ws = os.path.join(self.root, "poly-stats")
        self.cache = os.path.join(self.root, "cache")
        self.projects = os.path.join(self.root, "projects")   # no agent logs in here
        os.makedirs(self.projects)

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args):
        quiet = ["-q"] if args[0] == "tokens" else ["--no-open", "-q"]   # tokens has no page to open
        err = io.StringIO()
        with redirect_stderr(err):
            # Every source reads the empty directory, never the real home.
            code = cli.main(list(args) + quiet, homes={s.KEY: [self.projects] for s in sources.SOURCES})
        return code, err.getvalue()

    def test_jobs_reach_the_analyser(self):
        seen = []
        original = cli.analyse.analyse

        def fake(*a, **k):
            seen.append(k.get("jobs"))
            raise cli.analyse.NoCommits("stop here")

        cli.analyse.analyse = fake
        try:
            self.run_cli(self.repo, "--cache-dir", self.cache, "--no-tokens", "-j", "3")
            self.run_cli(self.repo, "--cache-dir", self.cache, "--no-tokens")
        finally:
            cli.analyse.analyse = original
        self.assertEqual(seen, [3, os.cpu_count() or 1])     # explicit, then one per core

    def test_full_run_into_the_sibling_workspace(self):
        code, err = self.run_cli(self.repo, "--cache-dir", self.cache)
        self.assertEqual((code, err), (0, ""))
        for name in ("index.html", "commit_bodies.js", "full_commit_data.json", "clocwork.json"):
            self.assertTrue(os.path.exists(os.path.join(self.ws, name)), name)
        with open(os.path.join(self.ws, "index.html")) as f:
            page = f.read()
        for p in ("__TITLE__", "__REPO_NAME__", "__DATA__", "__ANNOTATIONS__"):
            self.assertNotIn(p, page)
        self.assertIn("<h1><span>poly</span>", page)
        with open(os.path.join(self.ws, "full_commit_data.json")) as f:
            data = json.load(f)
        self.assertEqual(set(data["first_appearances"]), {"Copilot", "Cursor", "Claude Opus 4.6"})
        self.assertEqual(set(data["summary"]["head_snapshot"]["tests"]), {"Go", "Python", "JavaScript", "Java"})
        self.assertIsNone(data["summary"]["repo_url"])       # no remote: links omitted, not broken
        keys = os.listdir(self.cache)
        self.assertEqual(len(keys), 1)
        self.assertTrue(keys[0].startswith("poly-"))
        self.assertTrue(os.path.exists(os.path.join(self.cache, keys[0], "cloc_cache.json")))

    def test_title_from_config_in_the_repository(self):
        with open(os.path.join(self.repo, ".clocwork.toml"), "w") as f:
            f.write('title = "Poly Project"\n')
        self.assertEqual(self.run_cli(self.repo, "--cache-dir", self.cache)[0], 0)
        with open(os.path.join(self.ws, "index.html")) as f:
            self.assertIn("<title>Poly Project - Full Commit History</title>", f.read())

    def test_tokens_without_transcripts_is_not_an_error(self):
        self.assertEqual(self.run_cli("tokens", self.repo), (0, ""))
        self.assertTrue(os.path.exists(os.path.join(self.ws, "clocwork.json")))
        self.assertFalse(os.path.exists(os.path.join(self.ws, "token_usage.json")))

    def test_an_archive_of_an_unknown_version_is_an_error_not_a_traceback(self):
        os.makedirs(self.ws)
        with open(os.path.join(self.ws, "token_usage.json"), "w") as f:
            json.dump({"version": 99, "days": {}}, f)
        code, err = self.run_cli("tokens", self.repo)
        self.assertEqual(code, 2)
        self.assertIn("version 99", err)

    def test_a_damaged_archive_is_an_error_not_a_traceback(self):
        os.makedirs(self.ws)
        path = os.path.join(self.ws, "token_usage.json")
        for name, data in DAMAGED_ARCHIVES:
            with self.subTest(name):
                with open(path, "wb") as f:
                    f.write(data)
                # A connection another test left open can be collected here,
                # and its ResourceWarning would land in the captured stderr.
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", ResourceWarning)
                    code, err = self.run_cli("tokens", self.repo)
                self.assertEqual(code, 2, err)
                self.assertEqual(err.count("\n"), 1, err)
                self.assertIn(path, err)

    def test_a_run_over_a_damaged_tie_stops_before_attribution(self):
        # A tie with no models, to a commit of this history, raised KeyError
        # in attribution, which reads a met tie's models, until #141 refused
        # it on load; this keeps a full run, not only load, refusing it.
        os.makedirs(self.ws)
        head = subprocess.run(["git", "-C", self.repo, "rev-parse", "HEAD"], check=True,
                              capture_output=True, text=True).stdout.strip()
        data = json.loads(dict(DAMAGED_ARCHIVES)["version 3, a tie with no models"])
        record = data["days"]["2026-08-06"]["codex"]
        record["commits"] = {head: record["commits"].pop("abc123")}
        with open(os.path.join(self.ws, "token_usage.json"), "w") as f:
            json.dump(data, f)
        code, err = self.run_cli(self.repo, "--cache-dir", self.cache)
        self.assertEqual(code, 2, err)
        self.assertIn(f"lacks 'models' for commit {head}", err)

    def rename(self):
        renamed = os.path.join(self.root, "renamed")
        shutil.move(self.repo, renamed)
        return renamed

    def test_a_renamed_repository_keeps_its_workspace_and_cache(self):
        subprocess.run(["git", "-C", self.repo, "remote", "add", "origin", "git@github.com:x/poly.git"], check=True)
        self.assertEqual(self.run_cli(self.repo, "--cache-dir", self.cache)[0], 0)
        # A row no measurement makes: only a copy of the old cache carries it.
        old = paths.cache_path(self.repo, self.cache)
        with open(old) as f:
            cache = json.load(f)
        cache["commits"]["0" * 40] = []
        with open(old, "w") as f:
            json.dump(cache, f)
        renamed = self.rename()
        subprocess.run(["git", "-C", renamed, "remote", "set-url", "origin", "git@github.com:x/renamed.git"],
                       check=True)
        code, err = self.run_cli(renamed, "-o", self.ws, "--cache-dir", self.cache)
        self.assertEqual((code, err), (0, ""))
        ident = paths.read_identity(self.ws)
        self.assertEqual((ident["repo_remote"], ident["repo_path"]), ("https://github.com/x/renamed", renamed))
        with open(paths.cache_path(renamed, self.cache)) as f:
            self.assertIn("0" * 40, json.load(f)["commits"])

    def test_a_rename_is_reported_after_the_header(self):
        subprocess.run(["git", "-C", self.repo, "remote", "add", "origin", "git@github.com:x/poly.git"], check=True)
        self.assertEqual(self.run_cli("tokens", self.repo)[0], 0)
        subprocess.run(["git", "-C", self.repo, "remote", "set-url", "origin", "git@github.com:x/renamed.git"],
                       check=True)
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli.main(["tokens", self.repo], homes={s.KEY: [self.projects] for s in sources.SOURCES})
        self.assertEqual(code, 0)
        lines = out.getvalue().splitlines()
        self.assertTrue(lines[0].startswith("clocwork "), lines)
        self.assertIn("https://github.com/x/poly", lines[1])
        self.assertIn("renamed", lines[1])

    def test_a_renamed_repository_without_its_workspace_names_the_old_one(self):
        self.assertEqual(self.run_cli("tokens", self.repo)[0], 0)
        renamed = self.rename()
        code, err = self.run_cli("tokens", renamed)
        self.assertEqual(code, 2)
        self.assertIn(self.ws, err)
        self.assertFalse(os.path.exists(os.path.join(self.root, "renamed-stats")))

    def test_render_needs_no_repository(self):
        self.assertEqual(self.run_cli(self.repo, "--cache-dir", self.cache)[0], 0)
        os.remove(os.path.join(self.ws, "index.html"))
        shutil.rmtree(self.repo)
        self.assertEqual(self.run_cli("render", "-o", self.ws), (0, ""))
        self.assertTrue(os.path.exists(os.path.join(self.ws, "index.html")))

    def test_render_before_any_analysis_is_an_error_not_a_traceback(self):
        self.assertEqual(self.run_cli("tokens", self.repo), (0, ""))     # identity file, no data yet
        code, err = self.run_cli("render", "-o", self.ws)
        self.assertEqual(code, 2)
        self.assertIn("full_commit_data.json", err)

    def test_corrupt_analysis_file_is_an_error_not_a_traceback(self):
        self.assertEqual(self.run_cli(self.repo, "--cache-dir", self.cache)[0], 0)
        with open(os.path.join(self.ws, "full_commit_data.json"), "w") as f:
            f.write("{not json")
        code, err = self.run_cli("render", "-o", self.ws)
        self.assertEqual(code, 2)
        self.assertIn("not valid JSON", err)

    def test_render_refuses_a_directory_that_is_not_a_workspace(self):
        code, err = self.run_cli("render", "-o", self.root)
        self.assertEqual(code, 2)
        self.assertIn("clocwork.json", err)

    def test_mismatched_workspace_is_refused(self):
        self.assertEqual(self.run_cli(self.repo, "--cache-dir", self.cache)[0], 0)
        other = os.path.join(self.root, "other")
        os.makedirs(other)
        fx.make_repo(other)
        code, err = self.run_cli(other, "-o", self.ws, "--cache-dir", self.cache)
        self.assertEqual(code, 2)
        self.assertIn("-o", err)

    def test_not_a_repository(self):
        code, err = self.run_cli(self.root, "--cache-dir", self.cache)
        self.assertEqual(code, 2)
        self.assertIn(self.root, err)

    def test_invalid_config_names_the_file(self):
        bad = os.path.join(self.root, "bad.toml")
        with open(bad, "w") as f:
            f.write("[tests\n")
        code, err = self.run_cli(self.repo, "--config", bad, "--cache-dir", self.cache)
        self.assertEqual(code, 2)
        self.assertIn("bad.toml", err)

    def test_subdirectory_resolves_to_the_repository(self):
        self.assertEqual(self.run_cli(os.path.join(self.repo, "pkg"), "--cache-dir", self.cache)[0], 0)
        self.assertTrue(os.path.exists(os.path.join(self.ws, "index.html")))

    def test_a_run_archives_and_shows_every_agent_found(self):
        agent_logs.install("codex", os.path.join(self.root, "codex"), self.repo)
        agent_logs.install("gemini", os.path.join(self.root, "home", ".gemini"), self.repo)
        homes = {"claude-code": [self.projects],
                 "codex": codex.default_homes({"CODEX_HOME": os.path.join(self.root, "codex")}),
                 "gemini": gemini.default_homes({"GEMINI_CLI_HOME": os.path.join(self.root, "home")})}
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli.main([self.repo, "--no-open", "-v", "--cache-dir", self.cache], homes=homes)
        log = out.getvalue()
        lines = log.splitlines()
        self.assertEqual(code, 0)
        archive = tokens.load(os.path.join(self.ws, "token_usage.json"))
        self.assertEqual({key for day in archive.values() for key in day}, {"codex", "gemini"})
        self.assertEqual(sorted(archive), ["2026-05-23", "2026-05-29", "2026-06-12", "2026-08-26", "2026-09-07"])
        self.assertTrue(any(l.startswith("[1/3] Tokens: Codex CLI 4 days, Gemini CLI 1 day (") for l in lines), lines)
        for line in ("  scanned: 4 days of Codex CLI logs", "  scanned: 1 day of Gemini CLI logs",
                     # 1,866,762 from Codex CLI and 238,144 from Gemini CLI (tests/test_sources_*.py).
                     "  Archive now 5 days, 2,104,906 tokens (+5 days, +2,104,906 tokens)",
                     # The polyglot history credits Claude, Copilot and Cursor, never Codex or Gemini.
                     "3 AI commits get no share of a day and no estimate (Claude Code, Copilot CLI, Cursor): "
                     "no token logs from their agent cover their work"):
            self.assertIn(line, lines)
        self.assertIn("no logs: Claude Code (" + self.projects + ")", log)
        self.assertIn(f"Open: {os.path.join(self.ws, 'index.html')}", lines)
        # Not a terminal, so plain lines: no escape codes, no redraws.
        self.assertNotIn("\x1b", log)
        self.assertNotIn("\r", log)

    def test_the_tokens_command_keeps_the_line_the_daily_job_commits(self):
        agent_logs.install("codex", os.path.join(self.root, "codex"), self.repo)
        homes = {s.KEY: [self.projects] for s in sources.SOURCES}
        homes["codex"] = codex.default_homes({"CODEX_HOME": os.path.join(self.root, "codex")})
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(cli.main(["tokens", self.repo], homes=homes), 0)
        # The job runs `grep 'Archive now' | sed 's/^ *//'` and commits the result.
        self.assertEqual([l.lstrip(" ") for l in out.getvalue().splitlines() if "Archive now" in l],
                         ["Archive now 4 days, 1,866,762 tokens (+4 days, +1,866,762 tokens)"])

    def test_no_tokens_says_what_it_skipped(self):
        out = io.StringIO()
        with redirect_stdout(out):
            cli.main([self.repo, "--no-open", "--no-tokens", "--cache-dir", self.cache],
                     homes={s.KEY: [self.projects] for s in sources.SOURCES})
        self.assertTrue(any(l.startswith("[1/3] Tokens: skipped (--no-tokens) (")
                            for l in out.getvalue().splitlines()), out.getvalue())

    def test_the_test_share_line_is_kept_for_the_end_to_end_check(self):
        out = io.StringIO()
        with redirect_stdout(out):
            cli.main([self.repo, "--no-open", "--no-tokens", "--cache-dir", self.cache],
                     homes={s.KEY: [self.projects] for s in sources.SOURCES})
        self.assertIn("Test code at main: 11 of 20 code lines (55.0%)", out.getvalue().splitlines())

    def run_plain(self, *extra):
        """A run whose output is read: not quiet, and the token scan skipped so
        that the archive a test wrote is the one the analysis reads."""
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli.main([self.repo, "--no-open", "--no-tokens", "--cache-dir", self.cache] + list(extra),
                            homes={s.KEY: [self.projects] for s in sources.SOURCES})
        return code, out.getvalue()

    def archive_two_days(self):
        days = {}
        tokens.record(days, "2026-08-05", "claude-opus-5",
                      {"input": 100, "output": 200, "cache_read": 300, "cache_write": 400})
        tokens.record(days, "2026-08-06", "claude-opus-5",
                      {"input": 500, "output": 900, "cache_read": 1000, "cache_write": 600,
                       "write_5m": 200, "write_1h": 400}, effort="high")
        os.makedirs(self.ws, exist_ok=True)
        tokens.save(os.path.join(self.ws, "token_usage.json"), {d: {"claude-code": r} for d, r in days.items()})

    def output_path(self):
        return os.path.join(self.ws, "full_commit_data.json")

    def tokens_block(self):
        with open(self.output_path()) as f:
            return json.load(f)["summary"]["tokens"]

    def make_output_older(self, **changes):
        """The output as a release before the method was written it."""
        with open(self.output_path()) as f:
            data = json.load(f)
        del data["summary"]["tokens"]["method"]
        data["summary"]["tokens"].update(changes)
        with open(self.output_path(), "w") as f:
            json.dump(data, f)

    def test_the_first_run_over_an_older_output_prints_the_review_once(self):
        self.assertEqual(self.run_plain()[0], 0)
        self.archive_two_days()
        code, out = self.run_plain()                       # the output on disk is method 3: nothing to review
        self.assertEqual(code, 0)
        self.assertNotIn("Token review", out)
        self.assertEqual(self.tokens_block()["method"], 3)
        self.make_output_older(cost_usd=1.5)
        code, out = self.run_plain()
        lines = out.splitlines()
        self.assertEqual(code, 0)
        at = lines.index("Token review (method 1 -> 3):")
        # After the summary, whose lines keep their wording.
        self.assertLess(lines.index("Test code at main: 11 of 20 code lines (55.0%)"), at)
        self.assertTrue(any(l.startswith("Tokens: ") for l in lines[:at]), lines)
        self.assertIn("  archive: 2 days, 4,000 tokens (unchanged)", lines[at + 1:])
        self.assertIn("  effort: recorded for 1 of 2 days, 75.0% of tokens", lines[at + 1:])
        self.assertIn("  writes: cache lifetime recorded for 60.0% of cache-write tokens", lines[at + 1:])
        # claude-opus-5 lists, per million tokens, $5 input, $25 output, $0.50 cache read, $6.25 for a
        # five-minute cache write and $10 for a one-hour one. The two days archive_two_days writes:
        #   2026-08-05, a write of 400 with no lifetime recorded, priced at the share of the model's recorded
        #   writes that live five minutes (200 of the 600, one third), so 400 * (6.25 / 3 + 10 * 2 / 3) = 3,500:
        #     100 * 5 + 200 * 25 + 300 * 0.5 + 3,500 = 500 + 5,000 + 150 + 3,500 = 9,150
        #   2026-08-06, writes of 200 at five minutes and 400 at one hour:
        #     500 * 5 + 900 * 25 + 1,000 * 0.5 + 200 * 6.25 + 400 * 10 = 2,500 + 22,500 + 500 + 1,250 + 4,000 = 30,750
        # 39,900 per million is $0.0399. Both days are measured and none estimated, so the lifetime
        # cost is the measured one; and the lifetime figure of the output this run replaced, which the
        # run before it wrote from the same archive, is the same.
        block = self.tokens_block()
        self.assertEqual(block["estimated_total"], 0)
        self.assertAlmostEqual(block["cost_usd"], 0.0399)
        self.assertAlmostEqual(block["lifetime_cost_usd"], 0.0399)
        self.assertIn("  measured: $1.50 -> $0.04", lines[at + 1:])
        self.assertIn("  lifetime: $0.04 -> $0.04", lines[at + 1:])
        self.assertIn("  unpriced: 0 -> 0 tokens", lines[at + 1:])
        self.assertNotIn("\x1b", out)
        self.assertNotIn("\r", out)
        self.assertEqual(self.tokens_block()["method"], 3)
        self.assertNotIn("Token review", self.run_plain()[1])

    def test_a_run_over_a_method_2_output_prints_the_review_from_method_2(self):
        self.archive_two_days()
        self.assertEqual(self.run_plain()[0], 0)
        self.make_output_older(method=2)
        code, out = self.run_plain()
        self.assertEqual(code, 0)
        lines = out.splitlines()
        self.assertIn("Token review (method 2 -> 3):", lines)
        self.assertNotIn("Token review (method 1 -> 3):", lines)
        # No commit of this history is tied to a session, so the review has no commits row.
        self.assertFalse(any(l.startswith("  commits:") for l in lines), lines)
        self.assertNotIn("Token review", self.run_plain()[1])

    def test_a_run_over_a_version_2_archive_converts_it_and_names_the_kept_copy(self):
        self.assertEqual(self.run_plain()[0], 0)
        self.make_output_older()                           # an output from before the method was written
        archive = os.path.join(self.ws, "token_usage.json")
        with open(archive, "w") as f:
            json.dump({"version": 2, "days": {"2026-08-05": {"claude-code": {"turns": 3, "models": {
                "claude-opus-4-8": {"input": 10, "output": 20, "cache_read": 30, "cache_write": 40}}}}}}, f)
        with open(archive, "rb") as f:
            original = f.read()
        write_transcripts(os.path.join(self.projects, paths.claude_project_dir(self.repo)),
                          {"s1.jsonl": [turn("msg_1", "2026-08-06", effort="high")]})
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli.main([self.repo, "--no-open", "--cache-dir", self.cache],
                            homes={s.KEY: [] for s in sources.SOURCES} | {"claude-code": [self.projects]})
        lines = out.getvalue().splitlines()
        self.assertEqual(code, 0)
        at = lines.index("Token review (method 1 -> 3):")
        # 100 tokens archived as version 2, and 1,111 in the transcript's one turn.
        self.assertIn("  archive: 2 days, 1,211 tokens (was 0); the version 2 archive is kept as token_usage.v2.json",
                      lines[at + 1:])
        with open(archive) as f:
            self.assertEqual(json.load(f)["version"], 3)
        with open(os.path.join(self.ws, "token_usage.v2.json"), "rb") as f:
            self.assertEqual(f.read(), original)

    def test_a_fresh_workspace_prints_no_review(self):
        self.archive_two_days()                            # tokens, but no earlier output to compare with
        code, out = self.run_plain()
        self.assertEqual(code, 0)
        self.assertNotIn("Token review", out)
        self.assertEqual(self.tokens_block()["measured_total"], 4000)

    def test_a_run_with_no_tokens_either_side_prints_no_review(self):
        self.assertEqual(self.run_plain()[0], 0)
        self.make_output_older()
        self.assertNotIn("Token review", self.run_plain()[1])

    def test_quiet_prints_no_review(self):
        self.assertEqual(self.run_plain()[0], 0)
        self.archive_two_days()
        self.assertEqual(self.run_plain()[0], 0)
        self.make_output_older()
        code, out = self.run_plain("-q")
        self.assertEqual((code, out), (0, ""))

    def test_a_broken_previous_output_does_not_stop_the_run(self):
        self.assertEqual(self.run_plain()[0], 0)
        self.archive_two_days()
        for text in ("{", "", "[]", '{"summary": {"tokens": 5}}'):
            with self.subTest(text=text):
                with open(self.output_path(), "w") as f:
                    f.write(text)
                code, out = self.run_plain()
                self.assertEqual(code, 0)
                self.assertNotIn("Token review", out)
                self.assertEqual(self.tokens_block()["method"], 3)     # rewritten whole

    def test_quiet_and_verbose_cannot_be_combined(self):
        err = io.StringIO()
        with redirect_stderr(err), self.assertRaises(SystemExit) as caught:
            cli.main([self.repo, "-q", "-v"])
        self.assertEqual(caught.exception.code, 2)
        self.assertIn("not allowed with argument", err.getvalue())

    def test_an_interrupt_exits_130_without_a_traceback(self):
        original = cli.analyse.analyse

        def interrupted(*a, **k):
            raise KeyboardInterrupt

        cli.analyse.analyse = interrupted
        try:
            code, err = self.run_cli(self.repo, "--cache-dir", self.cache, "--no-tokens")
        finally:
            cli.analyse.analyse = original
        self.assertEqual((code, err), (130, "clocwork: interrupted\n"))

    def test_explicit_workspace_and_no_tokens(self):
        ws = os.path.join(self.root, "elsewhere")
        self.assertEqual(self.run_cli(self.repo, "-o", ws, "--no-tokens", "--cache-dir", self.cache)[0], 0)
        self.assertTrue(os.path.exists(os.path.join(ws, "index.html")))
        self.assertFalse(os.path.exists(self.ws))


class TestOldPython(unittest.TestCase):
    """A Python older than 3.11 is refused before any module that needs a
    newer one is read. Each case runs a fresh interpreter whose
    sys.version_info is replaced before clocwork is imported; below 3.11,
    tomllib is hidden too, as it is on a real 3.10."""

    def run_as(self, version, code):
        prelude = f"import sys; sys.version_info = {version!r}; sys.path.insert(0, 'src'); "
        if version < (3, 11):
            prelude += "sys.modules['tomllib'] = None; "
        return subprocess.run([sys.executable, "-c", prelude + code], cwd=ROOT,
                              capture_output=True, text=True, stdin=subprocess.DEVNULL)

    def assert_refused(self, result, shown):
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertEqual(result.stderr, f"clocwork: needs Python 3.11 or later; this is Python {shown} "
                                        f"({sys.executable})\n")

    def test_every_way_in_is_refused(self):
        ways = {
            "the clone's shim": "import runpy; sys.argv = ['clocwork', '--version']; "
                                "runpy.run_path('clocwork', run_name='__main__')",
            "python -m clocwork and the zipapp": "import runpy; sys.argv = ['clocwork', '--version']; "
                                                 "runpy.run_module('clocwork', run_name='__main__')",
            "the console script": "from clocwork.cli import main",
        }
        for way, code in ways.items():
            with self.subTest(way=way):
                self.assert_refused(self.run_as((3, 9, 6, "final", 0), code), "3.9.6")

    def test_3_10_is_refused_and_3_11_accepted(self):
        self.assert_refused(self.run_as((3, 10, 14, "final", 0), "import clocwork"), "3.10.14")
        result = self.run_as((3, 11, 0, "final", 0), "import clocwork; print(clocwork.__version__)")
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, cli.__version__ + "\n", ""))


if __name__ == "__main__":
    unittest.main()
