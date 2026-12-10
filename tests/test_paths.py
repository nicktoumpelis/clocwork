import json
from datetime import datetime
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from clocwork import __version__
from clocwork import analyse as an
from clocwork import cloc as cl
from clocwork import paths
from clocwork.sources import codex, gemini
from tests import repo_fixture as fx


def git(cwd, *args):
    return subprocess.run(["git"] + list(args), cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class TestSessionPaths(unittest.TestCase):
    """Every directory the repository's agent sessions can have run in, with
    the days it was the repository's: its own path, the path it had before a
    move, and every worktree a run saw."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.realpath(self.tmp.name)
        self.repo = os.path.join(self.root, "repo")
        os.makedirs(self.repo)
        git(self.repo, "init", "-q")
        git(self.repo, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "--allow-empty", "-m", "init")
        self.ws = os.path.join(self.root, "repo-stats")
        paths.check_identity(self.ws, self.repo, "0.1.0")
        self.ident_path = os.path.join(self.ws, paths.IDENTITY_FILE)

    def tearDown(self):
        self.tmp.cleanup()

    def stored(self):
        with open(self.ident_path) as f:
            return json.load(f).get("session_paths")

    def set_ident(self, **fields):
        with open(self.ident_path) as f:
            ident = json.load(f)
        ident.update(fields)
        with open(self.ident_path, "w") as f:
            json.dump(ident, f)

    def add_worktree(self, name, created):
        wt = os.path.join(self.root, name)
        git(self.repo, "worktree", "add", "-q", "-b", name, wt)
        # git writes commondir once, when the worktree is added.
        stamp = datetime.fromisoformat(created + "T12:00:00+00:00").timestamp()
        os.utime(os.path.join(git(wt, "rev-parse", "--absolute-git-dir"), "commondir"), (stamp, stamp))
        return wt

    @staticmethod
    def entry(path, since=None, until=None):
        return {"path": path, "since": since, "until": until}

    def test_the_repository_itself_is_unbounded(self):
        self.assertEqual(paths.remember_session_paths(self.ws, self.repo, "2026-08-10"), [self.entry(self.repo)])
        self.assertEqual(self.stored(), [self.entry(self.repo)])

    def test_a_worktree_counts_from_its_creation_to_the_first_run_without_it(self):
        wt = self.add_worktree("repo-feature", "2026-08-07")
        self.assertEqual(paths.remember_session_paths(self.ws, self.repo, "2026-08-10"),
                         [self.entry(self.repo), self.entry(wt, "2026-08-07")])
        git(self.repo, "worktree", "remove", wt)
        self.assertEqual(paths.remember_session_paths(self.ws, self.repo, "2026-08-12"),
                         [self.entry(self.repo), self.entry(wt, "2026-08-07", "2026-08-12")])
        # Later runs keep the closed window as it is.
        self.assertEqual(paths.remember_session_paths(self.ws, self.repo, "2026-09-01")[1],
                         self.entry(wt, "2026-08-07", "2026-08-12"))

    def test_run_from_a_worktree_the_main_checkout_is_unbounded(self):
        wt = self.add_worktree("repo-feature", "2026-08-07")
        self.set_ident(session_paths=[])   # no repo_path seed to stand in for the main checkout
        self.assertEqual(paths.remember_session_paths(self.ws, wt, "2026-08-10"),
                         [self.entry(wt), self.entry(self.repo)])

    def test_a_worktree_whose_directory_is_gone_keeps_its_creation_day(self):
        # git still lists it (prunable) until `git worktree prune`.
        wt = self.add_worktree("repo-feature", "2026-08-07")
        shutil.rmtree(wt)
        self.assertEqual(paths.remember_session_paths(self.ws, self.repo, "2026-08-10"),
                         [self.entry(self.repo), self.entry(wt, "2026-08-07")])

    def test_a_worktree_back_at_an_old_path_counts_only_from_its_new_start(self):
        wt = self.add_worktree("repo-feature", "2026-08-07")
        paths.remember_session_paths(self.ws, self.repo, "2026-08-10")
        git(self.repo, "worktree", "remove", wt)
        paths.remember_session_paths(self.ws, self.repo, "2026-08-12")
        git(self.repo, "worktree", "add", "-q", wt, "repo-feature")
        stamp = datetime.fromisoformat("2026-08-20T12:00:00+00:00").timestamp()
        os.utime(os.path.join(git(wt, "rev-parse", "--absolute-git-dir"), "commondir"), (stamp, stamp))
        self.assertEqual(paths.remember_session_paths(self.ws, self.repo, "2026-08-21")[1],
                         self.entry(wt, "2026-08-20"))

    def test_a_workspace_from_before_the_list_counts_its_old_path_up_to_today(self):
        # clocwork.json records the path of the workspace's first run; after
        # a move, that is where the earlier sessions were filed.
        self.set_ident(repo_path="/old/place/repo")
        self.assertEqual(paths.remember_session_paths(self.ws, self.repo, "2026-08-10"),
                         [self.entry("/old/place/repo", until="2026-08-10"), self.entry(self.repo)])

    def test_a_moved_repository_closes_its_old_path(self):
        paths.remember_session_paths(self.ws, self.repo, "2026-08-10")
        moved = os.path.join(self.root, "elsewhere", "repo")
        os.makedirs(os.path.dirname(moved))
        shutil.move(self.repo, moved)
        self.assertEqual(paths.remember_session_paths(self.ws, moved, "2026-08-11"),
                         [self.entry(self.repo, until="2026-08-11"), self.entry(moved)])

    def test_invalid_entries_are_dropped_and_the_valid_ones_kept(self):
        self.set_ident(session_paths=[self.entry("/kept"), None, "/a string", {"path": "relative"},
                                      self.entry("/bad-day", since="yesterday")])
        self.assertEqual(paths.remember_session_paths(self.ws, self.repo, "2026-08-10"),
                         [self.entry("/kept", until="2026-08-10"), self.entry(self.repo)])

    def test_an_unchanged_list_is_not_rewritten(self):
        paths.remember_session_paths(self.ws, self.repo, "2026-08-10")
        os.utime(self.ident_path, (1, 1))
        paths.remember_session_paths(self.ws, self.repo, "2026-08-11")
        self.assertEqual(os.stat(self.ident_path).st_mtime, 1)

    def test_a_sibling_directory_that_is_not_a_worktree_is_never_added(self):
        sibling = os.path.join(self.root, "repo-site")
        os.makedirs(sibling)
        git(sibling, "init", "-q")
        self.assertNotIn(sibling, [e["path"] for e in paths.remember_session_paths(self.ws, self.repo)])


class TestFindRepo(unittest.TestCase):
    def test_from_subdirectory(self):
        with tempfile.TemporaryDirectory() as d:
            real = os.path.realpath(d)
            git(real, "init", "-q")
            sub = os.path.join(real, "a", "b")
            os.makedirs(sub)
            self.assertEqual(paths.find_repo(sub), real)

    def test_not_a_repo_names_the_directory(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(paths.NotARepository) as ctx:
                paths.find_repo(d)
            self.assertIn(os.path.abspath(d), str(ctx.exception))

    def test_missing_directory(self):
        with self.assertRaises(paths.NotARepository):
            paths.find_repo("/no/such/directory/anywhere")


class TestWorkspaceAndCache(unittest.TestCase):
    def test_default_workspace_is_a_sibling(self):
        self.assertEqual(paths.default_workspace("/code/myapp"), "/code/myapp-stats")
        self.assertEqual(paths.default_workspace("/code/myapp/"), "/code/myapp-stats")

    def test_cache_key_is_readable_and_stable(self):
        k = paths.cache_key("/code/myapp")
        self.assertTrue(k.startswith("myapp-"))
        self.assertEqual(len(k), len("myapp-") + 12)
        self.assertEqual(k, paths.cache_key("/code/myapp"))
        self.assertNotEqual(k, paths.cache_key("/other/myapp"))

    def test_cache_key_does_not_depend_on_the_claude_encoding(self):
        # If the cache were keyed by Claude Code's scheme, an upstream change to
        # that scheme would relocate every cache directory.
        before = paths.cache_key("/code/myapp")
        original = paths.claude_project_dir
        paths.claude_project_dir = lambda repo: "changed-upstream-" + original(repo)
        try:
            self.assertEqual(paths.cache_key("/code/myapp"), before)
        finally:
            paths.claude_project_dir = original
        self.assertNotIn(original("/code/myapp"), before)

    def test_claude_project_dir(self):
        self.assertEqual(paths.claude_project_dir("/Users/nick/Library/Mobile Documents/com~apple~CloudDocs/MyApp"),
                         "-Users-nick-Library-Mobile-Documents-com-apple-CloudDocs-MyApp")
        self.assertEqual(paths.claude_project_dir("/tmp/Repo"), "-tmp-Repo")

    def test_cache_root_precedence(self):
        self.assertEqual(paths.cache_root("/x"), "/x")
        self.assertEqual(paths.cache_root(None, env={"XDG_CACHE_HOME": "/xdg"}), "/xdg/clocwork")
        self.assertEqual(paths.cache_root(None, env={}), os.path.expanduser("~/.cache/clocwork"))

    def test_cache_path(self):
        self.assertEqual(paths.cache_path("/code/myapp", "/x"),
                         os.path.join("/x", paths.cache_key("/code/myapp"), "cloc_cache.json"))


class TestCarryCache(unittest.TestCase):
    """The cache is keyed by path, its rows by content: a repository whose
    path changed takes the cache of an earlier path instead of measuring its
    whole history again."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def cache_for(self, repo, mtime):
        path = paths.cache_path(repo, self.root)
        os.makedirs(os.path.dirname(path))
        with open(path, "w") as f:
            json.dump({"version": cl.Cache.VERSION, "commits": {repo: []}}, f)
        os.utime(path, (mtime, mtime))
        return os.path.dirname(path)

    def test_the_newest_earlier_cache_is_copied_to_the_new_path(self):
        old = self.cache_for("/code/myapp", mtime=200)
        self.cache_for("/old/myapp", mtime=100)
        with open(os.path.join(old, "blame_cache.json"), "w") as f:
            f.write("{}")
        got = paths.carry_cache("/code/renamed", ["/old/myapp", "/code/myapp", "/code/renamed"], self.root)
        self.assertEqual(got, old)
        new = paths.cache_path("/code/renamed", self.root)
        self.assertEqual(sorted(os.listdir(os.path.dirname(new))), ["blame_cache.json", "cloc_cache.json"])
        with open(new) as f:
            self.assertEqual(json.load(f)["commits"], {"/code/myapp": []})
        self.assertTrue(os.path.exists(os.path.join(old, "cloc_cache.json")))      # copied, not moved

    def test_an_existing_cache_is_never_replaced(self):
        self.cache_for("/code/myapp", mtime=200)
        mine = self.cache_for("/code/renamed", mtime=100)
        self.assertIsNone(paths.carry_cache("/code/renamed", ["/code/myapp"], self.root))
        self.assertEqual(os.stat(os.path.join(mine, "cloc_cache.json")).st_mtime, 100)

    def test_no_earlier_cache_carries_nothing(self):
        self.assertIsNone(paths.carry_cache("/code/renamed", ["/code/myapp", "/code/renamed"], self.root))
        self.assertFalse(os.path.exists(os.path.dirname(paths.cache_path("/code/renamed", self.root))))


class TestRemoteUrl(unittest.TestCase):
    def check(self, remote, want):
        with tempfile.TemporaryDirectory() as d:
            git(d, "init", "-q")
            if remote:
                git(d, "remote", "add", "origin", remote)
            self.assertEqual(paths.remote_url(d), want)

    def test_github_ssh_and_https(self):
        self.check("git@github.com:x/y.git", "https://github.com/x/y")
        self.check("https://github.com/x/y", "https://github.com/x/y")
        self.check("ssh://git@github.com/x/y.git", "https://github.com/x/y")

    def test_gitlab_and_bitbucket(self):
        self.check("git@gitlab.com:x/y.git", "https://gitlab.com/x/y")
        self.check("https://bitbucket.org/x/y.git", "https://bitbucket.org/x/y")
        self.check("https://gitlab.com/group/sub/repo.git", "https://gitlab.com/group/sub/repo")

    def test_host_case_user_prefix_and_port(self):
        self.check("https://GitHub.com/x/y", "https://github.com/x/y")
        self.check("https://user:token@github.com/x/y.git", "https://github.com/x/y")
        self.check("ssh://github.com:22/x/y.git", "https://github.com/x/y")

    def test_unknown_host_and_no_remote(self):
        self.check("git@example.com:x/y.git", None)
        self.check(None, None)

    def test_parse_remote_forms(self):
        self.assertEqual(paths.parse_remote("git@example.com:x/y.git"), ("example.com", "x/y"))
        self.assertEqual(paths.parse_remote("ssh://git@example.com/x/y"), ("example.com", "x/y"))
        self.assertEqual(paths.parse_remote("https://example.com/x/y/"), ("example.com", "x/y"))
        self.assertIsNone(paths.parse_remote("not a remote"))
        self.assertIsNone(paths.parse_remote("/local/path"))
        self.assertIsNone(paths.parse_remote("https://github.com/x"))     # no owner/name


class TestIdentity(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = os.path.join(self.tmp.name, "repo")
        os.makedirs(self.repo)
        git(self.repo, "init", "-q")
        git(self.repo, "remote", "add", "origin", "git@github.com:x/repo.git")
        self.ws = os.path.join(self.tmp.name, "repo-stats")

    def tearDown(self):
        self.tmp.cleanup()

    def other_repo(self, name, remote):
        other = os.path.join(self.tmp.name, name)
        os.makedirs(other)
        git(other, "init", "-q")
        if remote:
            git(other, "remote", "add", "origin", remote)
        return other

    def test_first_run_creates_the_workspace_and_writes_the_file(self):
        ident = paths.check_identity(self.ws, self.repo, "0.1.0")
        with open(os.path.join(self.ws, paths.IDENTITY_FILE)) as f:
            on_disk = json.load(f)
        self.assertEqual(on_disk["repo_remote"], "https://github.com/x/repo")
        self.assertEqual(on_disk["repo_name"], "repo")
        self.assertEqual(on_disk["version"], "0.1.0")
        self.assertEqual(ident, on_disk)

    def test_same_repo_by_remote_passes_even_from_another_path(self):
        paths.check_identity(self.ws, self.repo, "0.1.0")
        clone = self.other_repo("clone", "https://github.com/x/repo")
        self.assertEqual(paths.check_identity(self.ws, clone, "0.1.0")["repo_name"], "repo")

    def test_other_repo_is_refused_naming_both(self):
        paths.check_identity(self.ws, self.repo, "0.1.0")
        other = self.other_repo("other", "git@github.com:x/other.git")
        with self.assertRaises(paths.WorkspaceMismatch) as ctx:
            paths.check_identity(self.ws, other, "0.1.0")
        message = str(ctx.exception)
        self.assertIn("x/repo", message)
        self.assertIn("x/other", message)
        self.assertIn("-o", message)

    def test_path_is_the_fallback_without_a_remote(self):
        git(self.repo, "remote", "remove", "origin")
        paths.check_identity(self.ws, self.repo, "0.1.0")
        other = self.other_repo("other", None)
        with self.assertRaises(paths.WorkspaceMismatch):
            paths.check_identity(self.ws, other, "0.1.0")

    def test_read_identity_of_a_plain_directory_is_none(self):
        os.makedirs(self.ws)
        self.assertIsNone(paths.read_identity(self.ws))

    def test_unknown_host_still_guards_by_remote(self):
        # A self-hosted remote gets no commit links but still an identity, so a
        # second checkout of the same repository is recognised.
        git(self.repo, "remote", "set-url", "origin", "git@git.example.com:team/repo.git")
        ident = paths.check_identity(self.ws, self.repo, "0.1.0")
        self.assertEqual(ident["repo_remote"], "git.example.com/team/repo")
        clone = self.other_repo("clone", "https://git.example.com/team/repo")
        paths.check_identity(self.ws, clone, "0.1.0")   # no raise
        other = self.other_repo("other", "https://git.example.com/team/other")
        with self.assertRaises(paths.WorkspaceMismatch):
            paths.check_identity(self.ws, other, "0.1.0")

    def test_corrupt_or_incomplete_identity_is_an_error_not_a_traceback(self):
        os.makedirs(self.ws)
        path = os.path.join(self.ws, paths.IDENTITY_FILE)
        with open(path, "w") as f:
            f.write("{not json")
        with self.assertRaises(paths.WorkspaceMismatch):
            paths.read_identity(self.ws)
        with open(path, "w") as f:
            f.write('{"version": "0.1.0"}')
        with self.assertRaises(paths.WorkspaceMismatch):
            paths.check_identity(self.ws, self.repo, "0.1.0")


class TestRoots(unittest.TestCase):
    """A repository's root commits survive a rename of its folder and its
    remote, so they are what tells a renamed repository from another."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.realpath(self.tmp.name)
        self.repo = os.path.join(self.root, "myapp")
        os.makedirs(self.repo)
        self.ws = os.path.join(self.root, "myapp-stats")
        os.makedirs(self.ws)

    def tearDown(self):
        self.tmp.cleanup()

    def write_data(self, data):
        with open(os.path.join(self.ws, "full_commit_data.json"), "w") as f:
            f.write(data if isinstance(data, str) else json.dumps(data))

    def test_a_repository_has_its_first_commit_as_root(self):
        hashes = fx.make_repo(self.repo)
        self.assertEqual(paths.repo_roots(self.repo), [hashes[0]])

    def test_an_empty_repository_has_no_roots(self):
        git(self.repo, "init", "-q")
        self.assertEqual(paths.repo_roots(self.repo), [])

    def test_recorded_roots_prefer_the_identity_field(self):
        self.write_data({"commits": [{"full_hash": "f0e1"}]})
        self.assertEqual(paths.recorded_roots(self.ws, {"repo_roots": ["abc"]}), ["abc"])

    def test_recorded_roots_fall_back_to_the_first_analysed_commit(self):
        self.write_data({"commits": [{"full_hash": "f0e1"}, {"full_hash": "a1b2"}]})
        self.assertEqual(paths.recorded_roots(self.ws, {}), ["f0e1"])

    def test_recorded_roots_of_a_workspace_with_neither_are_empty(self):
        self.assertEqual(paths.recorded_roots(self.ws, {}), [])
        self.write_data("{not json")
        self.assertEqual(paths.recorded_roots(self.ws, {}), [])
        self.write_data({"commits": []})
        self.assertEqual(paths.recorded_roots(self.ws, {"repo_roots": "abc"}), [])
        self.write_data({"commits": [{"hash": "f0e"}]})
        self.assertEqual(paths.recorded_roots(self.ws, {"repo_roots": [1, 2]}), [])


class TestRename(unittest.TestCase):
    """A repository renamed (its remote, its folder, or both) keeps its
    workspace: the shared root commit says it is the same repository."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.realpath(self.tmp.name)
        self.repo = os.path.join(self.root, "myapp")
        os.makedirs(self.repo)
        fx.make_repo(self.repo)
        git(self.repo, "remote", "add", "origin", "git@github.com:x/myapp.git")
        self.ws = os.path.join(self.root, "myapp-stats")
        self.ident_path = os.path.join(self.ws, paths.IDENTITY_FILE)
        paths.check_identity(self.ws, self.repo, "0.1.0")

    def tearDown(self):
        self.tmp.cleanup()

    def write_ident(self, ident):
        with open(self.ident_path, "w") as f:
            json.dump(ident, f)

    def write_data(self, data):
        with open(os.path.join(self.ws, "full_commit_data.json"), "w") as f:
            json.dump(data, f)

    def rename(self, name="renamed", remote="git@github.com:x/renamed.git"):
        renamed = os.path.join(self.root, name)
        shutil.move(self.repo, renamed)
        if remote:
            git(renamed, "remote", "set-url", "origin", remote)
        return renamed

    def test_a_new_workspace_records_its_roots(self):
        self.assertEqual(paths.read_identity(self.ws)["repo_roots"], paths.repo_roots(self.repo))

    def test_a_renamed_remote_with_the_same_root_is_accepted(self):
        git(self.repo, "remote", "set-url", "origin", "git@github.com:x/renamed.git")
        ident, was = paths.claim_workspace(self.ws, self.repo, "0.1.0")
        self.assertEqual(was, "https://github.com/x/myapp")
        self.assertEqual(ident["repo_remote"], "https://github.com/x/renamed")
        self.assertEqual(paths.read_identity(self.ws)["repo_remote"], "https://github.com/x/renamed")

    def test_a_renamed_folder_and_remote_update_path_and_name(self):
        renamed = self.rename()
        ident, was = paths.claim_workspace(self.ws, renamed, "0.1.0")
        self.assertEqual((ident["repo_path"], ident["repo_name"]), (renamed, "renamed"))
        self.assertEqual(was, "https://github.com/x/myapp")
        on_disk = paths.read_identity(self.ws)
        self.assertEqual((on_disk["repo_path"], on_disk["repo_name"]), (renamed, "renamed"))

    def test_a_renamed_folder_without_a_remote_is_accepted_by_root(self):
        git(self.repo, "remote", "remove", "origin")
        os.remove(self.ident_path)
        paths.check_identity(self.ws, self.repo, "0.1.0")
        renamed = self.rename(remote=None)
        ident, was = paths.claim_workspace(self.ws, renamed, "0.1.0")
        self.assertEqual((ident["repo_path"], ident["repo_name"], was), (renamed, "renamed", self.repo))

    def test_a_different_root_is_still_refused(self):
        shutil.rmtree(self.repo)       # its recorded path is gone: only the root tells them apart
        other = os.path.join(self.root, "other")
        os.makedirs(other)
        fx.make_polyglot_repo(other)
        git(other, "remote", "add", "origin", "git@github.com:x/other.git")
        with self.assertRaises(paths.WorkspaceMismatch) as ctx:
            paths.claim_workspace(self.ws, other, "0.1.0")
        self.assertIn("x/other", str(ctx.exception))
        self.assertEqual(paths.read_identity(self.ws)["repo_remote"], "https://github.com/x/myapp")

    def test_a_workspace_without_roots_or_data_is_still_refused(self):
        ident = paths.read_identity(self.ws)
        del ident["repo_roots"]
        self.write_ident(ident)
        git(self.repo, "remote", "set-url", "origin", "git@github.com:x/renamed.git")
        with self.assertRaises(paths.WorkspaceMismatch):
            paths.claim_workspace(self.ws, self.repo, "0.1.0")

    def test_roots_are_recorded_on_a_matching_run(self):
        ident = paths.read_identity(self.ws)
        del ident["repo_roots"]
        self.write_ident(ident)
        self.assertIsNone(paths.claim_workspace(self.ws, self.repo, "0.1.0")[1])
        self.assertEqual(paths.read_identity(self.ws)["repo_roots"], paths.repo_roots(self.repo))

    def test_a_workspace_from_before_roots_is_recognised_by_its_data(self):
        ident = paths.read_identity(self.ws)
        del ident["repo_roots"]
        self.write_ident(ident)
        self.write_data({"commits": [{"full_hash": paths.repo_roots(self.repo)[0]}]})
        git(self.repo, "remote", "set-url", "origin", "git@github.com:x/renamed.git")
        self.assertEqual(paths.claim_workspace(self.ws, self.repo, "0.1.0")[1], "https://github.com/x/myapp")

    def test_a_plain_move_updates_the_path_and_keeps_the_name(self):
        os.makedirs(os.path.join(self.root, "elsewhere"))
        moved = self.rename(name=os.path.join("elsewhere", "myapp"), remote=None)
        ident, was = paths.claim_workspace(self.ws, moved, "0.1.0")
        self.assertEqual((ident["repo_path"], ident["repo_name"], was), (moved, "myapp", None))
        self.assertEqual(paths.read_identity(self.ws)["repo_path"], moved)

    def test_a_renamed_folder_with_the_same_remote_takes_the_new_name(self):
        renamed = self.rename(remote=None)
        ident, was = paths.claim_workspace(self.ws, renamed, "0.1.0")
        self.assertEqual((ident["repo_path"], ident["repo_name"], was), (renamed, "renamed", self.repo))

    def test_a_live_clone_run_against_the_workspace_leaves_it_as_it_is(self):
        # A second clone or linked worktree pointed at the main workspace with
        # -o is not a move: the main checkout is still there.
        clone = os.path.join(self.root, "myapp-clone")
        git(self.root, "clone", "-q", self.repo, clone)
        git(clone, "remote", "set-url", "origin", "git@github.com:x/myapp.git")
        before = paths.read_identity(self.ws)
        ident, was = paths.claim_workspace(self.ws, clone, "0.1.0")
        self.assertEqual((ident, was), (before, None))
        self.assertEqual(paths.read_identity(self.ws), before)

    def test_a_live_clone_without_a_remote_is_still_refused(self):
        git(self.repo, "remote", "remove", "origin")
        os.remove(self.ident_path)
        paths.check_identity(self.ws, self.repo, "0.1.0")
        clone = os.path.join(self.root, "myapp-clone")
        git(self.root, "clone", "-q", self.repo, clone)
        git(clone, "remote", "remove", "origin")
        with self.assertRaises(paths.WorkspaceMismatch):
            paths.claim_workspace(self.ws, clone, "0.1.0")

    def test_a_workspace_used_with_o_is_found_without_it(self):
        # Run once with -o and the old workspace, then without: the old one
        # now records this path, and an empty new one must not start beside it.
        renamed = self.rename()
        paths.claim_workspace(self.ws, renamed, "0.1.0")
        new_ws = os.path.join(self.root, "renamed-stats")
        with self.assertRaises(paths.WorkspaceMismatch) as ctx:
            paths.claim_workspace(new_ws, renamed, "0.1.0")
        self.assertIn(self.ws, str(ctx.exception))
        self.assertFalse(os.path.exists(new_ws))

    def test_a_moved_workspace_without_a_list_keeps_its_old_path(self):
        # No session_paths yet: the old path must survive repo_path's update.
        moved = self.rename()
        paths.claim_workspace(self.ws, moved, "0.1.0")
        entries = paths.remember_session_paths(self.ws, moved, "2026-12-09")
        self.assertIn({"path": self.repo, "since": None, "until": "2026-12-09"}, entries)
        self.assertIn({"path": moved, "since": None, "until": None}, entries)

    def test_the_old_workspace_of_a_renamed_repository_stops_the_run(self):
        renamed = self.rename()
        new_ws = os.path.join(self.root, "renamed-stats")
        with self.assertRaises(paths.WorkspaceMismatch) as ctx:
            paths.claim_workspace(new_ws, renamed, "0.1.0")
        self.assertIn(self.ws, str(ctx.exception))
        self.assertIn(new_ws, str(ctx.exception))
        self.assertFalse(os.path.exists(new_ws))

    def test_a_sibling_whose_repository_still_exists_is_ignored(self):
        # A second clone or a linked worktree starts its own workspace, as before.
        clone = os.path.join(self.root, "myapp-clone")
        git(self.root, "clone", "-q", self.repo, clone)
        ident, was = paths.claim_workspace(os.path.join(self.root, "myapp-clone-stats"), clone, "0.1.0")
        self.assertEqual((ident["repo_path"], was), (clone, None))

    def test_a_sibling_of_another_repository_is_ignored(self):
        other = os.path.join(self.root, "other")
        os.makedirs(other)
        fx.make_polyglot_repo(other)
        shutil.rmtree(self.repo)          # myapp-stats now records a path that is gone
        ident, was = paths.claim_workspace(os.path.join(self.root, "other-stats"), other, "0.1.0")
        self.assertEqual((ident["repo_path"], was), (other, None))

    def test_an_unreadable_sibling_is_skipped(self):
        broken = os.path.join(self.root, "broken-stats")
        os.makedirs(broken)
        with open(os.path.join(broken, paths.IDENTITY_FILE), "w") as f:
            f.write("{not json")
        renamed = self.rename()
        with self.assertRaises(paths.WorkspaceMismatch) as ctx:      # still finds myapp-stats
            paths.claim_workspace(os.path.join(self.root, "renamed-stats"), renamed, "0.1.0")
        self.assertIn(self.ws, str(ctx.exception))
        self.assertNotIn(broken, str(ctx.exception))

    def test_a_repository_that_absorbed_another_is_not_it_renamed(self):
        # Its roots include the absorbed repository's, but are not the same set.
        mono = os.path.join(self.root, "mono")
        os.makedirs(mono)
        fx.make_polyglot_repo(mono)
        fx._git(mono, "pull", "-q", "--no-rebase", "--no-edit", "--allow-unrelated-histories", self.repo, "main")
        self.assertEqual(len(paths.repo_roots(mono)), 2)
        shutil.rmtree(self.repo)
        with self.assertRaises(paths.WorkspaceMismatch):
            paths.claim_workspace(self.ws, mono, "0.1.0")
        ident, was = paths.claim_workspace(os.path.join(self.root, "mono-stats"), mono, "0.1.0")
        self.assertEqual((ident["repo_path"], was), (mono, None))

    def test_a_workspace_named_with_o_elsewhere_is_made(self):
        # The search guards the default workspace only: -o elsewhere is a choice.
        renamed = self.rename()
        chosen = os.path.join(self.root, "chosen")
        ident, was = paths.claim_workspace(chosen, renamed, "0.1.0")
        self.assertEqual((ident["repo_path"], was), (renamed, None))
        self.assertTrue(os.path.exists(os.path.join(chosen, paths.IDENTITY_FILE)))

    def test_an_up_to_date_workspace_is_not_rewritten(self):
        paths.claim_workspace(self.ws, self.repo, "0.1.0")
        os.utime(self.ident_path, (1, 1))
        self.assertIsNone(paths.claim_workspace(self.ws, self.repo, "0.1.0")[1])
        self.assertEqual(os.stat(self.ident_path).st_mtime, 1)


class TestInheritedGitEnvironment(unittest.TestCase):
    """A GIT_DIR or GIT_WORK_TREE inherited from a hook or a wrapper names
    another repository; every git and cloc call must still read the one it
    was given."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = os.path.realpath(cls.tmp.name)
        cls.repo, cls.other = os.path.join(root, "myapp"), os.path.join(root, "other")
        for path, remote in ((cls.repo, "git@github.com:acme/myapp.git"), (cls.other, "git@github.com:acme/other.git")):
            os.makedirs(os.path.join(path, "Sources", "Core"))
            fx._write(path, "Sources/Core/main.swift", fx.SWIFT_V1)
            fx._git(path, "init", "-q", "-b", "main")
            fx._git(path, "remote", "add", "origin", remote)
            fx._git(path, "add", ".")
            fx._git(path, "commit", "-q", "-m", "Initial " + os.path.basename(path))
        os.makedirs(os.path.join(cls.other, "Elsewhere"))
        fx._write(cls.other, "Elsewhere/note.py", "print(1)\n")
        fx._git(cls.other, "add", ".")
        fx._git(cls.other, "commit", "-q", "-m", "Second")
        cls.head = fx._git(cls.repo, "rev-parse", "HEAD")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def inherited(self):
        other_git = os.path.join(self.other, ".git")
        return mock.patch.dict(os.environ, {
            "GIT_DIR": other_git, "GIT_WORK_TREE": self.other, "GIT_COMMON_DIR": other_git,
            "GIT_INDEX_FILE": os.path.join(other_git, "index"),
            "GIT_OBJECT_DIRECTORY": os.path.join(other_git, "objects")})

    def test_the_environment_would_mislead_a_plain_git_call(self):
        # The premise: without the fix, git reads the other repository.
        with self.inherited():
            self.assertEqual(git(self.repo, "rev-parse", "--show-toplevel"), self.other)

    def test_paths_reads_the_given_repository(self):
        with self.inherited():
            self.assertEqual(paths.find_repo(os.path.join(self.repo, "Sources")), self.repo)
            self.assertEqual(paths.remote_key(self.repo), "github.com/acme/myapp")

    def test_analyse_reads_the_given_repository(self):
        with self.inherited():
            self.assertEqual(an.git(self.repo, "rev-parse", "HEAD").strip(), self.head)
            self.assertEqual([c["message"] for c in an.parse_log(self.repo, "main")], ["Initial myapp"])

    def test_sources_read_the_given_repository(self):
        with self.inherited():
            self.assertTrue(codex.commit_lookup(self.repo)(self.head))
            self.assertEqual(sorted(gemini.tracked_directories(self.repo)), ["Sources", "Sources/Core"])

    @unittest.skipUnless(shutil.which("cloc"), "cloc is not installed")
    def test_cloc_reads_the_given_repository(self):
        with self.inherited():
            self.assertEqual(cl.learn_extensions(self.repo, self.head), {"swift": "Swift"})
            self.assertEqual(set(cl.run_cloc(["--git", self.head], self.repo)) - {"header", "SUM"}, {"Swift"})

    def test_the_environment_drops_what_git_clears_for_another_repository(self):
        # git's own list, less the `git -c` settings it passes to a submodule.
        listed = git(self.repo, "rev-parse", "--local-env-vars").split()
        kept = {"GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT"}
        with mock.patch.dict(os.environ, {name: "x" for name in listed}):
            env = paths.git_env(GIT_TERMINAL_PROMPT="0")
        self.assertEqual({name for name in listed if name in env}, kept)
        self.assertEqual((env["GIT_TERMINAL_PROMPT"], env["PATH"]), ("0", os.environ["PATH"]))


class TestBuild(unittest.TestCase):
    """Which clocwork made a workspace's output: the version always, the
    commit only when the package runs from a clone of clocwork itself."""

    def package_in(self, root, *parts):
        """A stand-in clocwork package at root/parts, returning its paths.py."""
        pkg = os.path.join(root, *parts, "clocwork")
        os.makedirs(pkg)
        module = os.path.join(pkg, "paths.py")
        with open(module, "w") as f:
            f.write("# stand-in\n")
        return module

    @staticmethod
    def git(cwd, *args):
        """git without an inherited GIT_DIR, which would send these commits to
        another repository, and without a global signing setting."""
        return subprocess.run(["git", "-c", "commit.gpgsign=false"] + list(args), cwd=cwd, check=True,
                              capture_output=True, text=True, env=paths.git_env()).stdout.strip()

    def commit_all(self, repo):
        self.git(repo, "init", "-q")
        self.git(repo, "add", "-A")
        self.git(repo, "-c", "user.name=T", "-c", "user.email=t@t", "commit", "-qm", "c")
        return self.git(repo, "rev-parse", "--short", "HEAD")

    def test_undecodable_git_output_reports_no_commit(self):
        # The stamp is informational; it must never stop a run.
        error = UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")
        with mock.patch.object(paths, "_git", side_effect=error):
            self.assertEqual(paths.build(), {"version": __version__, "commit": None})

    def test_an_installed_package_reports_its_version_and_no_commit(self):
        with tempfile.TemporaryDirectory() as d:
            module = self.package_in(os.path.realpath(d), "lib", "site-packages")
            with mock.patch.object(paths, "__file__", module):
                self.assertEqual(paths.build(), {"version": __version__, "commit": None})

    def test_a_clone_reports_its_commit(self):
        with tempfile.TemporaryDirectory() as d:
            repo = os.path.realpath(d)
            module = self.package_in(repo, "src")
            sha = self.commit_all(repo)
            with mock.patch.object(paths, "__file__", module):
                self.assertEqual(paths.build(), {"version": __version__, "commit": sha})

    def test_a_clone_with_changes_is_marked_dirty(self):
        with tempfile.TemporaryDirectory() as d:
            repo = os.path.realpath(d)
            module = self.package_in(repo, "src")
            sha = self.commit_all(repo)
            with open(module, "a") as f:
                f.write("# edited\n")
            with mock.patch.object(paths, "__file__", module):
                self.assertEqual(paths.build()["commit"], sha + "-dirty")

    def test_untracked_files_do_not_make_a_clone_dirty(self):
        with tempfile.TemporaryDirectory() as d:
            repo = os.path.realpath(d)
            module = self.package_in(repo, "src")
            sha = self.commit_all(repo)
            open(os.path.join(repo, "scratch 2.py"), "w").close()
            with mock.patch.object(paths, "__file__", module):
                self.assertEqual(paths.build()["commit"], sha)

    def test_a_package_installed_inside_another_repository_reports_no_commit(self):
        # A virtualenv inside some project's checkout: that project's commit
        # says nothing about which clocwork is running.
        with tempfile.TemporaryDirectory() as d:
            repo = os.path.realpath(d)
            module = self.package_in(repo, ".venv", "lib", "site-packages")
            self.commit_all(repo)
            with mock.patch.object(paths, "__file__", module):
                self.assertEqual(paths.build(), {"version": __version__, "commit": None})

    def test_a_package_reached_by_a_differently_cased_path_still_reports_its_commit(self):
        with tempfile.TemporaryDirectory() as d:
            repo = os.path.realpath(d)
            module = self.package_in(repo, "src")
            sha = self.commit_all(repo)
            swapped = module.swapcase()
            if not os.path.exists(swapped):
                self.skipTest("case-sensitive file system")
            with mock.patch.object(paths, "__file__", swapped):
                self.assertEqual(paths.build()["commit"], sha)

    def test_a_failing_status_reports_no_commit_rather_than_a_clean_one(self):
        with tempfile.TemporaryDirectory() as d:
            repo = os.path.realpath(d)
            module = self.package_in(repo, "src")
            self.commit_all(repo)
            real = paths._git
            def failing_status(cwd, *args):
                return (128, "") if "status" in args else real(cwd, *args)
            with mock.patch.object(paths, "__file__", module), mock.patch.object(paths, "_git", failing_status):
                self.assertIsNone(paths.build()["commit"])

    def test_a_package_inside_a_zipapp_reports_no_commit(self):
        with mock.patch.object(paths, "__file__", "/nowhere/clocwork.pyz/clocwork/paths.py"):
            self.assertEqual(paths.build(), {"version": __version__, "commit": None})

    def test_without_git_the_version_still_comes_back(self):
        with mock.patch.object(paths.subprocess, "run", side_effect=FileNotFoundError("git")):
            self.assertEqual(paths.build(), {"version": __version__, "commit": None})

    def test_this_checkout_reports_its_own_head(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if not os.path.exists(os.path.join(root, ".git")):
            self.skipTest("not running from a clone")
        head = self.git(root, "rev-parse", "--short", "HEAD")
        self.assertIn(paths.build()["commit"], (head, head + "-dirty"))


if __name__ == "__main__":
    unittest.main()
