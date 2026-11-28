"""Which commit a tool call made and which commit a turn led to."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

from clocwork import ties
from tests import repo_fixture as fx

T = 1795176000                                   # 2026-11-20T12:00:00Z


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def commit(repo, name, subject, at):
    """One commit of a file called `name`, authored and committed at `at`."""
    fx._write(repo, name, subject + "\n")
    fx._git(repo, "add", ".")
    fx._git(repo, "commit", "-q", "-m", subject, date=iso(at))


class TestRepoCommits(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = tmp.name
        fx._git(self.repo, "init", "-q", "-b", "main")

    def test_commits_of_every_ref_with_author_time_and_subject(self):
        commit(self.repo, "a.py", "Add parser", T)
        fx._git(self.repo, "checkout", "-q", "-b", "side")
        commit(self.repo, "b.py", "Fix lexer", T + 60)
        fx._git(self.repo, "checkout", "-q", "main")
        found = ties.repo_commits(self.repo)
        self.assertEqual({(c.at, c.subject) for c in found}, {(T, "Add parser"), (T + 60, "Fix lexer")})
        self.assertEqual({c.hash for c in found},
                         set(fx._git(self.repo, "log", "--all", "--format=%H").split()))

    def test_author_time_survives_a_rewrite(self):
        commit(self.repo, "a.py", "Add parser", T)
        fx._git(self.repo, "commit", "-q", "--amend", "--no-edit", date=iso(T + 900))
        (c,) = ties.repo_commits(self.repo)
        self.assertEqual(c.at, T)
        # The rewrite did move the commit time, so the commit time is the wrong key.
        self.assertEqual(int(fx._git(self.repo, "log", "-1", "--format=%ct")), T + 900)

    def test_since_bounds_the_log(self):
        commit(self.repo, "a.py", "Add parser", T)
        commit(self.repo, "b.py", "Fix lexer", T + 3 * 86400)
        self.assertEqual([c.at for c in ties.repo_commits(self.repo, since="2026-11-22")], [T + 3 * 86400])

    def test_merges_are_left_out(self):
        commit(self.repo, "a.py", "Add parser", T)
        fx._git(self.repo, "checkout", "-q", "-b", "side")
        commit(self.repo, "b.py", "Fix lexer", T + 60)
        fx._git(self.repo, "checkout", "-q", "main")
        commit(self.repo, "c.py", "Add printer", T + 120)
        fx._git(self.repo, "merge", "-q", "--no-ff", "-m", "Merge side", "side", date=iso(T + 180))
        self.assertEqual(sorted(c.subject for c in ties.repo_commits(self.repo)),
                         ["Add parser", "Add printer", "Fix lexer"])

    def test_a_subject_with_a_tab_is_kept_whole(self):
        commit(self.repo, "a.py", "Add\tparser", T)
        self.assertEqual([c.subject for c in ties.repo_commits(self.repo)], ["Add\tparser"])

    def test_a_subject_with_a_line_separator_other_than_newline_is_kept_whole(self):
        # str.splitlines() would break these into several lines; git does not.
        for name, separator in (("U+2028", "\u2028"), ("form feed", "\x0c"), ("U+0085", "\x85"),
                                ("vertical tab", "\x0b")):
            with self.subTest(separator=name):
                with tempfile.TemporaryDirectory() as d:
                    fx._git(d, "init", "-q", "-b", "main")
                    subject = "Add parser and%slexer" % separator
                    commit(d, "a.py", subject, T)
                    self.assertEqual([c.subject for c in ties.repo_commits(d)], [subject])

    def test_a_path_that_is_not_a_repository_has_no_commits(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(ties.repo_commits(d), [])
            self.assertEqual(ties.repo_commits(os.path.join(d, "absent")), [])

    def test_git_missing_is_no_commits(self):
        with mock.patch("subprocess.run", side_effect=FileNotFoundError):
            self.assertEqual(ties.repo_commits("/anywhere"), [])


class TestIsCommit(unittest.TestCase):
    def test_a_git_commit_is_recognised(self):
        for command in ("git commit -q -m x", "cd /r && git -C /r commit -F m", "git add . && git commit --amend"):
            with self.subTest(command=command):
                self.assertTrue(ties.is_commit(command))

    def test_other_commands_are_not(self):
        for command in ("git status", "git log --oneline", "echo commit", "ls | grep git; echo commit"):
            with self.subTest(command=command):
                self.assertFalse(ties.is_commit(command))

    COMMITS = (
        'git commit -q -m "x"',
        "git commit",
        "cd repo && git commit -m x",
        "git add -A && git commit -q -F msg",
        "git -C repo commit -m x",
        'git -C "my repo" commit -m x',
        "git -c user.name=T -c commit.gpgsign=false commit -q -m x",
        "git --no-pager commit --amend --no-edit",
        "git -p commit -m x",
        "git --paginate commit -m x",
        "git --git-dir=.git --work-tree=. commit -m x",
        "git --git-dir .git commit -m x",
        "git status\ngit commit -m x",
        "git commit -m \"$(cat <<'EOF'\nSubject\nEOF\n)\"",
        "git \\\n  commit -m x",
    )
    NOT_COMMITS = (
        "git add commit.md",
        "git diff -- src/commit.py",
        "git log --grep commit",
        "git status # before commit",
        "git show commit-msg",
        "git cherry-pick abc",
        "gitk commit",
        "git commit-tree abc",
        "git -C commit status",
        "git log\necho commit",
    )

    # Commands of a few tens of thousands of characters that hold no commit,
    # shaped to make a backtracking pattern try every way of reading them.
    ADVERSARIAL = (
        ("many quoted -c values", "git" + ' -c "a"' * 6000),
        ("many -c name=value pairs", "git" + " -c a=b" * 6000),
        ("many -C paths that are git", "git -C " * 4000),
        ("a long run of spaces", "git" + " " * 40000 + "x"),
        ("a long unterminated quote", 'git -c "' + "a" * 40000),
        ("many unterminated quotes", 'git -c "a' * 6000),
        ("many git words", "git status " * 4000),
        ("many value options", "git" + " --git-dir" * 6000),
        ("many line continuations", "git" + " \\\n" * 10000 + "x"),
    )

    # Run in a child process that imports ADVERSARIAL from this class, so the
    # inputs are defined in one place. A pattern that backtracks without end
    # never returns from is_commit, so the time is bounded from outside: the
    # child is killed at the timeout and the test fails, rather than hanging.
    TIMED = """
import json, time
from clocwork import ties
from tests.test_ties import TestIsCommit

rows = []
for name, command in TestIsCommit.ADVERSARIAL:
    start = time.perf_counter()
    without = ties.is_commit(command)
    middle = time.perf_counter()
    with_commit = ties.is_commit(command + " && git commit -q -m x")
    end = time.perf_counter()
    rows.append([name, len(command), max(middle - start, end - middle), without, with_commit])
print(json.dumps(rows))
"""
    TIMEOUT = 60                                      # seconds, for every input together
    BOUND = 0.25                                      # seconds, for each; a linear read takes a few milliseconds

    def test_a_long_command_is_matched_in_time_linear_in_its_length(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        env = dict(os.environ, PYTHONPATH=os.pathsep.join(
            [os.path.join(root, "src")] + ([os.environ["PYTHONPATH"]] if os.environ.get("PYTHONPATH") else [])))
        try:
            run = subprocess.run([sys.executable, "-B", "-c", self.TIMED], cwd=root, env=env,
                                 capture_output=True, text=True, timeout=self.TIMEOUT)
        except subprocess.TimeoutExpired:
            self.fail(f"is_commit did not finish the long commands within {self.TIMEOUT} seconds: "
                      "the pattern backtracks")
        self.assertEqual(run.returncode, 0, run.stderr)
        rows = json.loads(run.stdout)
        self.assertEqual([row[0] for row in rows], [name for name, _ in self.ADVERSARIAL])
        for name, length, seconds, without, with_commit in rows:
            with self.subTest(command=name):
                self.assertGreater(length, 20000)
                self.assertFalse(without)
                # The same command with a commit after it is still a commit.
                self.assertTrue(with_commit)
                self.assertLess(seconds, self.BOUND)

    def test_commit_must_be_gits_subcommand(self):
        for command in self.COMMITS:
            with self.subTest(command=command):
                self.assertTrue(ties.is_commit(command))
        for command in self.NOT_COMMITS:
            with self.subTest(command=command):
                self.assertFalse(ties.is_commit(command))


class TestResolve(unittest.TestCase):
    A, B = ties.Commit("a" * 40, T, "Add parser"), ties.Commit("b" * 40, T, "Fix lexer")

    def test_a_quiet_commit_is_found_by_author_time(self):
        self.assertEqual(ties.resolve({"c1": (T - 3, T + 1, "git commit -q -F msg.txt")}, [self.A]),
                         {"c1": [self.A]})

    def test_the_bracket_has_two_seconds_of_slack_and_no_more(self):
        for start, end, found in ((T + 1, T + 2, True), (T + 2, T + 5, True), (T + 3, T + 5, False),
                                  (T - 9, T - 2, True), (T - 9, T - 3, False)):
            with self.subTest(start=start, end=end):
                self.assertEqual(bool(ties.resolve({"c1": (start, end, "git commit -q")}, [self.A])), found)

    def test_two_sessions_committing_in_the_same_second_are_told_apart_by_subject(self):
        calls = {"c1": (T - 1, T + 1, 'git commit -q -m "Add parser"'),
                 "c2": (T - 1, T + 1, 'git commit -q -m "Fix lexer"')}
        self.assertEqual(ties.resolve(calls, [self.A, self.B]), {"c1": [self.A], "c2": [self.B]})

    def test_one_command_that_makes_several_commits_gets_them_all(self):
        cmd = 'git commit -q -m "Add parser" a.py && git commit -q -m "Fix lexer" b.py'
        self.assertEqual(ties.resolve({"c1": (T - 1, T + 1, cmd)}, [self.B, self.A]), {"c1": [self.A, self.B]})

    def test_the_commits_of_a_call_are_ordered_by_time_then_hash(self):
        early = ties.Commit("f" * 40, T - 1, "Add parser")
        late = ties.Commit("0" * 40, T + 1, "Fix lexer")
        tie_a = ties.Commit("1" * 40, T, "Add parser again")
        tie_b = ties.Commit("2" * 40, T, "Add parser twice")
        cmd = " && ".join('git commit -m "%s"' % c.subject for c in (late, tie_b, tie_a, early))
        got = ties.resolve({"c1": (T - 1, T + 1, cmd)}, [late, tie_b, early, tie_a])
        self.assertEqual(got, {"c1": [early, tie_a, tie_b, late]})

    def test_an_unnamed_commit_two_calls_could_both_have_made_goes_to_neither(self):
        calls = {"c1": (T - 1, T + 1, "git commit -q -F m"), "c2": (T - 1, T + 1, "git commit -q -F m")}
        self.assertEqual(ties.resolve(calls, [self.A]), {})

    def test_a_named_claim_removes_a_commit_from_the_unnamed(self):
        calls = {"c1": (T - 1, T + 1, 'git commit -q -m "Add parser"'), "c2": (T - 1, T + 1, "git commit -q -F m")}
        self.assertEqual(ties.resolve(calls, [self.A]), {"c1": [self.A]})

    def test_an_empty_subject_never_names_a_commit(self):
        empty = ties.Commit("c" * 40, T, "")
        other = ties.Commit("d" * 40, T, "Other")
        self.assertEqual(ties.resolve({"c1": (T - 1, T + 1, "git commit -q --allow-empty-message")},
                                      [empty, other]), {})

    def test_a_call_with_several_unnamed_candidates_gets_none(self):
        self.assertEqual(ties.resolve({"c1": (T - 1, T + 1, "git commit -q -F m")}, [self.A, self.B]), {})

    def test_only_the_start_of_a_long_subject_has_to_be_in_the_command(self):
        subject = "Tie a session's turns to the commit that followed them, after a rewrite"
        long_commit = ties.Commit("e" * 40, T, subject)
        cmd = 'git commit -q -m "%s"' % subject[:ties.SUBJECT]
        self.assertEqual(ties.resolve({"c1": (T - 1, T + 1, cmd)}, [long_commit]), {"c1": [long_commit]})

    def test_a_call_gets_only_the_commits_it_names_when_it_names_any(self):
        cmd = 'git commit -q -m "Add parser"'
        self.assertEqual(ties.resolve({"c1": (T - 1, T + 1, cmd)}, [self.A, self.B]), {"c1": [self.A]})

    def test_a_commit_outside_every_bracket_is_ignored(self):
        self.assertEqual(ties.resolve({"c1": (T + 100, T + 101, 'git commit -m "Add parser"')}, [self.A]), {})

    def test_copies_of_one_commit_under_two_hashes_are_one_commit_the_lowest_hash(self):
        # A cherry-pick, a rebase whose source ref survives or a backup branch:
        # the same author time and subject under another hash.
        low, high = ties.Commit("1" * 40, T, "Add parser"), ties.Commit("9" * 40, T, "Add parser")
        for commits in ([low, high], [high, low]):
            with self.subTest(first=commits[0].hash[0]):
                self.assertEqual(ties.resolve({"c1": (T - 1, T + 1, 'git commit -q -m "Add parser"')}, commits),
                                 {"c1": [low]})
                # Unnamed, the two copies were two candidates and neither was given.
                self.assertEqual(ties.resolve({"c1": (T - 1, T + 1, "git commit -q -F msg")}, commits),
                                 {"c1": [low]})

    def test_commits_of_one_second_with_other_subjects_are_not_copies(self):
        same_subject_later = ties.Commit("0" * 40, T + 1, "Add parser")
        cmd = 'git commit -q -m "Add parser" && git commit -q -m "Fix lexer"'
        self.assertEqual(ties.resolve({"c1": (T - 1, T + 2, cmd)}, [self.B, self.A, same_subject_later]),
                         {"c1": [self.A, self.B, same_subject_later]})

    def test_two_calls_that_both_name_a_commit_both_get_it(self):
        # One call replayed by a resumed session under another id.
        calls = {"c1": (T - 1, T + 1, 'git commit -q -m "Add parser"'),
                 "c2": (T - 2, T + 1, 'git commit -q -m "Add parser"')}
        self.assertEqual(ties.resolve(calls, [self.A]), {"c1": [self.A], "c2": [self.A]})

    def test_a_call_with_two_candidates_gets_none_and_one_with_a_sole_candidate_gets_it(self):
        later = ties.Commit("c" * 40, T + 10, "Fix lexer")
        calls = {"wide": (T - 1, T + 11, "git commit -q -F m"), "narrow": (T - 1, T + 1, "git commit -q -F m")}
        self.assertEqual(ties.resolve(calls, [self.A, later]), {"narrow": [self.A]})

    def test_no_calls_resolve_nothing(self):
        self.assertEqual(ties.resolve({}, [self.A]), {})
        self.assertEqual(ties.resolve({"c1": (T, T, "git commit")}, []), {})


class TestTie(unittest.TestCase):
    X, Y = ties.Commit("a" * 40, T + 10, "x"), ties.Commit("b" * 40, T + 30, "y")
    R = {"cx": [X], "cy": [Y]}

    def test_a_turn_goes_to_the_next_commit_of_its_session(self):
        s = {"s": ([(T, "t1"), (T + 10, "t2"), (T + 11, "t3"), (T + 31, "t4")], [(T + 10, "cx"), (T + 30, "cy")])}
        self.assertEqual(ties.tie(s, self.R), {"t1": [self.X], "t2": [self.X], "t3": [self.Y]})

    def test_an_unresolved_call_carries_its_turns_forward(self):
        s = {"s": ([(T, "t1"), (T + 6, "t2")], [(T + 5, "failed"), (T + 30, "cy")])}
        self.assertEqual(ties.tie(s, self.R), {"t1": [self.Y], "t2": [self.Y]})

    def test_a_session_that_never_commits_ties_nothing(self):
        self.assertEqual(ties.tie({"s": ([(T, "t1")], [])}, self.R), {})

    def test_a_replayed_tail_is_tied_by_the_session_that_goes_on_to_commit(self):
        # Session a ends untied after t2; b replays a's turns and its commit, then commits y.
        a = ([(T, "t1"), (T + 11, "t2")], [(T + 10, "cx")])
        b = ([(T, "t1"), (T + 11, "t2"), (T + 20, "t3")], [(T + 10, "cx"), (T + 30, "cy")])
        want = {"t1": [self.X], "t2": [self.Y], "t3": [self.Y]}
        self.assertEqual(ties.tie({"a": a, "b": b}, self.R), want)
        self.assertEqual(ties.tie({"b": b, "a": a}, self.R), want)

    def test_the_earliest_following_commit_wins_across_forks(self):
        b = ([(T, "t1")], [(T + 30, "cy")])
        c = ([(T, "t1")], [(T + 10, "cx")])
        self.assertEqual(ties.tie({"b": b, "c": c}, self.R), {"t1": [self.X]})

    def test_turns_and_events_may_arrive_in_any_order(self):
        s = {"s": ([(T + 11, "t3"), (T, "t1"), (T + 10, "t2")], [(T + 30, "cy"), (T + 10, "cx")])}
        self.assertEqual(ties.tie(s, self.R), {"t1": [self.X], "t2": [self.X], "t3": [self.Y]})

    def test_events_that_tie_in_time_are_taken_in_call_id_order(self):
        both = {"c1": [self.X], "c2": [self.Y]}
        s = {"s": ([(T, "t1")], [(T + 10, "c2"), (T + 10, "c1")])}
        self.assertEqual(ties.tie(s, both), {"t1": [self.X]})


if __name__ == "__main__":
    unittest.main()
