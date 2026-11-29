import json
import os
import tempfile
import unittest
from unittest import mock

from clocwork import agents, paths, ties
from clocwork import sources as src
from clocwork import tokens as tu
from clocwork.sources import claude_code as cc
from clocwork.sources import codex, copilot, gemini, kilo
from tests import repo_fixture as fx


# A turn() argument left out, as against one passed as None: the first writes
# no key at all, the second writes JSON null, and a reader meets both.
ABSENT = object()


def turn(msg_id, date, model="claude-opus-5", output=10, cache_read=1000,
         effort=ABSENT, cache_creation=ABSENT, time="12:00:00"):
    """One assistant record in the shape Claude Code writes. `effort` is the
    record's top-level effort and `cache_creation` the usage's split of its
    cache writes by lifetime; each is written as given, of any JSON type,
    and left out when not passed."""
    rec = {
        "type": "assistant",
        "timestamp": date + "T" + time + ".000Z",
        "uuid": msg_id + "-uuid",
        "message": {
            "id": msg_id,
            "model": model,
            "usage": {
                "input_tokens": 1,
                "output_tokens": output,
                "cache_read_input_tokens": cache_read,
                "cache_creation_input_tokens": 100,
            },
        },
    }
    if effort is not ABSENT:
        rec["effort"] = effort
    if cache_creation is not ABSENT:
        rec["message"]["usage"]["cache_creation"] = cache_creation
    return json.dumps(rec)


def write_transcripts(directory, files):
    os.makedirs(directory, exist_ok=True)
    for name, lines in files.items():
        with open(os.path.join(directory, name), "w") as f:
            f.write("\n".join(lines) + "\n")


def commit_call(call_id, date, time, command, msg_id=None, **turn_fields):
    """An assistant record that issues a Bash tool call; it is a turn too."""
    rec = json.loads(turn(msg_id or call_id + "-msg", date, time=time, **turn_fields))
    rec["message"]["content"] = [{"type": "tool_use", "id": call_id, "name": "Bash",
                                  "input": {"command": command}}]
    return json.dumps(rec)


def call_result(call_id, date, time):
    """The user record that carries a tool call's result."""
    return json.dumps({"type": "user", "timestamp": date + "T" + time + ".000Z", "uuid": call_id + "-result",
                       "message": {"role": "user", "content": [
                           {"type": "tool_result", "tool_use_id": call_id, "content": ""}]}})


# The day the tie tests work on, and the turns they write unless they say.
TIE_DAY = "2026-11-20"
TIE_TURN = {"model": "claude-sonnet-5-5", "effort": "high"}


def tie_turn(msg_id, time, date=TIE_DAY, **fields):
    return turn(msg_id, date, time=time, **{**TIE_TURN, **fields})


def tie_call(call_id, time, command, date=TIE_DAY, **fields):
    return commit_call(call_id, date, time, command, **{**TIE_TURN, **fields})


def make_repo(repo):
    os.makedirs(repo, exist_ok=True)
    fx._git(repo, "init", "-q", "-b", "main")
    return repo


def make_commit(repo, subject, stamp):
    """Commit a file of its own in `repo`, authored and committed at `stamp`
    (ISO 8601), and return the commit's full hash."""
    name = "f%d.txt" % len(os.listdir(repo))
    with open(os.path.join(repo, name), "w") as f:
        f.write(subject + "\n")
    fx._git(repo, "add", name)
    fx._git(repo, "commit", "-q", "-m", subject, date=stamp)
    return fx._git(repo, "rev-parse", "HEAD")


def quiet_commit_session(repo, directory, first=None):
    """The plainest tie: "Add parser" is committed quietly at 12:10:00 by a
    call that ran from 12:09:58 to 12:10:01, after two turns and before one
    more. Returns the commit's hash. `first` replaces the first turn."""
    h = make_commit(repo, "Add parser", TIE_DAY + "T12:10:00+00:00")
    write_transcripts(directory, {"s1.jsonl": [
        first or tie_turn("msg_t1", "12:00:00"),
        tie_turn("msg_t2", "12:05:00"),
        tie_call("toolu_c1", "12:09:58", 'git commit -q -m "Add parser"'),
        call_result("toolu_c1", TIE_DAY, "12:10:01"),
        tie_turn("msg_t4", "12:20:00"),
    ]})
    return h


class TestRegistry(unittest.TestCase):
    def test_every_claude_name_belongs_to_claude_code(self):
        for name in ("Claude Opus 4.6", "Claude Opus 5 (1M)", "Claude Sonnet 3.5", agents.UNKNOWN_CLAUDE):
            with self.subTest(name=name):
                self.assertIs(src.source_for(name), cc)

    def test_codex_commits_belong_to_the_codex_reader(self):
        self.assertIs(src.source_for("Codex"), codex)

    def test_gemini_commits_belong_to_the_gemini_reader(self):
        self.assertIs(src.source_for("Gemini"), gemini)

    def test_copilot_commits_belong_to_the_copilot_reader(self):
        self.assertIs(src.source_for("Copilot"), copilot)

    def test_kilo_code_commits_belong_to_the_kilo_reader(self):
        # The fork and its parent must not claim each other: a Kilo commit's
        # tokens come from the kilo store and an OpenCode one's from the
        # opencode store, and no commit may carry both.
        self.assertIs(src.source_for("Kilo Code"), kilo)
        self.assertIsNot(src.source_for("OpenCode"), kilo)

    def test_antigravity_s_trailers_carry_its_tokens(self):
        self.assertIs(src.source_for("Antigravity"), src.by_key("antigravity"))
        self.assertIsNot(src.source_for("Gemini"), src.by_key("antigravity"))

    def test_agents_without_a_reader_belong_to_no_source(self):
        for name in ["Cursor", "Devin", "aider", "Gemini Code Assist",
                     "OpenCode GitHub agent", "Misc", "", None]:
            with self.subTest(name=name):
                self.assertIsNone(src.source_for(name))

    def test_no_agent_name_matches_two_sources(self):
        names = [n for _needle, n in agents.VENDORS] + [
            "Claude Opus 4.6", "Claude Opus 5 (1M)", "Claude Sonnet 3.5", agents.UNKNOWN_CLAUDE,
            "Codex Cloud", "Gemini Code Assist"]
        for name in names:
            with self.subTest(name=name):
                self.assertLessEqual(sum(1 for s in src.SOURCES if s.AGENT.search(name)), 1)

    def test_by_key(self):
        self.assertIs(src.by_key("claude-code"), cc)
        self.assertIs(src.by_key("codex"), codex)
        self.assertIs(src.by_key("gemini"), gemini)
        self.assertIs(src.by_key("copilot"), copilot)
        self.assertIs(src.by_key("kilo"), kilo)
        self.assertIsNone(src.by_key("an-agent-from-the-future"))


class TestTranscriptDir(unittest.TestCase):
    def test_returns_none_when_absent(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(cc.transcript_dir("/no/such/repo", d))

    def test_returns_directory_when_present(self):
        with tempfile.TemporaryDirectory() as d:
            want = os.path.join(d, paths.claude_project_dir("/tmp/Repo"))
            os.makedirs(want)
            self.assertEqual(cc.transcript_dir("/tmp/Repo", d), want)


class TestClaudeCodeScan(unittest.TestCase):
    def test_no_transcripts_in_any_home_is_none(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(cc.scan("/no/such/repo", [d]))

    def test_the_repository_directory_is_found_under_a_home(self):
        with tempfile.TemporaryDirectory() as d:
            write_transcripts(os.path.join(d, paths.claude_project_dir("/tmp/Repo")),
                              {"a.jsonl": [turn("m1", "2026-08-06")]})
            result = cc.scan("/tmp/Repo", [os.path.join(d, "absent"), d])
            self.assertEqual(result.days["2026-08-06"]["turns"], 1)
            self.assertEqual(result.skipped, 0)

    @staticmethod
    def entry(path, since=None, until=None):
        return {"path": path, "since": since, "until": until}

    def test_the_folders_of_every_session_path_are_read_as_one(self):
        # A worktree's sessions are filed under the worktree's own path. Its
        # folder and the repository's are read with one set of message ids;
        # a folder no entry names (a sibling project) is not read.
        with tempfile.TemporaryDirectory() as d:
            write_transcripts(os.path.join(d, paths.claude_project_dir("/tmp/Repo")),
                              {"a.jsonl": [turn("m1", "2026-08-06")]})
            write_transcripts(os.path.join(d, paths.claude_project_dir("/tmp/Repo-feature")),
                              {"b.jsonl": [turn("m1", "2026-08-06"), turn("m2", "2026-08-07")]})
            write_transcripts(os.path.join(d, paths.claude_project_dir("/tmp/Repo-site")),
                              {"c.jsonl": [turn("m3", "2026-08-08")]})
            result = cc.scan("/tmp/Repo", [d], [self.entry("/tmp/Repo"), self.entry("/tmp/Repo-feature"),
                                                self.entry("/tmp/Repo-gone")])
        self.assertEqual(sorted(result.days), ["2026-08-06", "2026-08-07"])
        self.assertEqual(result.days["2026-08-06"]["turns"], 1)

    def test_a_worktree_folder_alone_is_enough(self):
        with tempfile.TemporaryDirectory() as d:
            write_transcripts(os.path.join(d, paths.claude_project_dir("/tmp/Repo-feature")),
                              {"b.jsonl": [turn("m2", "2026-08-07")]})
            self.assertEqual(list(cc.scan("/tmp/Repo", [d], [self.entry("/tmp/Repo-feature")]).days), ["2026-08-07"])
            self.assertIsNone(cc.scan("/tmp/Repo", [d]))

    def test_a_session_path_counts_only_its_own_days(self):
        # The path was this repository's worktree from 08-06 to 08-08. A
        # session there before or after was someone else's, and must not
        # enter an archive that can never shrink.
        with tempfile.TemporaryDirectory() as d:
            write_transcripts(os.path.join(d, paths.claude_project_dir("/tmp/Repo-review")), {"a.jsonl": [
                turn("m1", "2026-08-05"), turn("m2", "2026-08-06"), turn("m3", "2026-08-08"),
                turn("m4", "2026-08-09")]})
            days = cc.scan("/tmp/Repo", [d], [self.entry("/tmp/Repo-review", "2026-08-06", "2026-08-08")]).days
        self.assertEqual(sorted(days), ["2026-08-06", "2026-08-08"])

    def test_a_turn_outside_one_folder_s_days_still_counts_from_another(self):
        # Read first, the out-of-window copy must not mark the turn as seen.
        with tempfile.TemporaryDirectory() as d:
            old, own = os.path.join(d, "old"), os.path.join(d, "own")
            write_transcripts(old, {"a.jsonl": [turn("m1", "2026-08-09")]})
            write_transcripts(own, {"b.jsonl": [turn("m1", "2026-08-09")]})
            days = cc.scan_directories([(old, None, "2026-08-08"), (own, None, None)]).days
        self.assertEqual(days["2026-08-09"]["turns"], 1)

    def test_buckets_by_date_and_model(self):
        with tempfile.TemporaryDirectory() as d:
            write_transcripts(d, {"a.jsonl": [
                turn("m1", "2026-08-06"),
                turn("m2", "2026-08-06", model="claude-fable-5-1"),
                turn("m3", "2026-08-07"),
            ]})
            days = cc.scan_directory(d).days
            self.assertEqual(sorted(days), ["2026-08-06", "2026-08-07"])
            self.assertEqual(days["2026-08-06"]["turns"], 2)
            self.assertEqual(sorted(days["2026-08-06"]["models"]), ["claude-fable-5-1", "claude-opus-5"])
            self.assertEqual(tu.model_counts(days["2026-08-06"])["claude-opus-5"],
                             {"input": 1, "output": 10, "cache_read": 1000, "cache_write": 100})

    def test_two_models_at_two_efforts_in_one_session_are_four_buckets(self):
        with tempfile.TemporaryDirectory() as d:
            write_transcripts(d, {"a.jsonl": [
                turn("a", "2026-11-20", model="claude-sonnet-5-5", effort="high"),
                turn("b", "2026-11-20", model="claude-sonnet-5-5", effort="xhigh"),
                turn("c", "2026-11-20", model="claude-opus-5-5", effort="high"),
                turn("d", "2026-11-20", model="claude-opus-5-5", effort="medium"),
            ]})
            day = cc.scan_directory(d).days["2026-11-20"]
        self.assertEqual({(m, e) for m, e, _ in tu.buckets(day)},
                         {("claude-sonnet-5-5", "high"), ("claude-sonnet-5-5", "xhigh"),
                          ("claude-opus-5-5", "high"), ("claude-opus-5-5", "medium")})
        self.assertEqual(day["turns"], 4)

    def test_a_turn_without_a_usable_effort_is_unrecorded(self):
        with tempfile.TemporaryDirectory() as d:
            write_transcripts(d, {"a.jsonl": [
                turn("a", "2026-11-20"),                      # no effort key at all
                turn("b", "2026-11-20", effort=None),
                turn("c", "2026-11-20", effort=""),
                turn("d", "2026-11-20", effort=3),
                turn("e", "2026-11-20", effort={"a": 1}),
            ]})
            day = cc.scan_directory(d).days["2026-11-20"]
        self.assertEqual(list(day["models"]["claude-opus-5"]), ["unrecorded"])
        self.assertEqual(day["models"]["claude-opus-5"]["unrecorded"]["turns"], 5)

    def test_cache_writes_are_split_by_lifetime_when_the_turn_says(self):
        # The second turn writes 100 tokens too but does not say for how long,
        # so only the first turn's 100 are split.
        with tempfile.TemporaryDirectory() as d:
            write_transcripts(d, {"a.jsonl": [
                turn("a", "2026-11-20", effort="high",
                     cache_creation={"ephemeral_5m_input_tokens": 40, "ephemeral_1h_input_tokens": 60}),
                turn("b", "2026-11-20", effort="high"),
            ]})
            day = cc.scan_directory(d).days["2026-11-20"]
        b = day["models"]["claude-opus-5"]["high"]
        self.assertEqual((b["cache_write"], b["write_5m"], b["write_1h"]), (200, 40, 60))

    def test_a_cache_creation_that_is_not_a_breakdown_records_no_lifetime(self):
        with tempfile.TemporaryDirectory() as d:
            write_transcripts(d, {"a.jsonl": [
                turn("a", "2026-11-20", effort="high", cache_creation=7),
                turn("b", "2026-11-20", effort="high", cache_creation="x"),
                turn("c", "2026-11-20", effort="high", cache_creation=[]),
                turn("d", "2026-11-20", effort="high", cache_creation={"ephemeral_5m_input_tokens": "many"}),
            ]})
            day = cc.scan_directory(d).days["2026-11-20"]
        b = day["models"]["claude-opus-5"]["high"]
        self.assertEqual((b["cache_write"], b.get("write_5m", 0), b.get("write_1h", 0)), (400, 0, 0))

    def test_lifetimes_that_overshoot_are_held_to_the_cache_write(self):
        with tempfile.TemporaryDirectory() as d:
            write_transcripts(d, {"a.jsonl": [
                turn("a", "2026-11-20", effort="high",
                     cache_creation={"ephemeral_5m_input_tokens": 90, "ephemeral_1h_input_tokens": 90}),
            ]})
            day = cc.scan_directory(d).days["2026-11-20"]
        b = day["models"]["claude-opus-5"]["high"]
        self.assertEqual((b["cache_write"], b["write_5m"], b["write_1h"]), (100, 90, 10))

    def test_replayed_message_ids_are_counted_once(self):
        with tempfile.TemporaryDirectory() as d:
            write_transcripts(d, {
                "a.jsonl": [turn("m1", "2026-08-06"), turn("m2", "2026-08-06")],
                "b.jsonl": [turn("m1", "2026-08-06"), turn("m3", "2026-08-06")],
            })
            days = cc.scan_directory(d).days
            self.assertEqual(days["2026-08-06"]["turns"], 3)
            self.assertEqual(tu.model_counts(days["2026-08-06"])["claude-opus-5"]["output"], 30)

    def test_non_assistant_and_usageless_records_are_ignored(self):
        with tempfile.TemporaryDirectory() as d:
            write_transcripts(d, {"a.jsonl": [
                json.dumps({"type": "user", "timestamp": "2026-08-06T12:00:00Z", "message": {"id": "u1"}}),
                json.dumps({"type": "assistant", "timestamp": "2026-08-06T12:00:00Z",
                            "message": {"id": "m9", "model": "claude-opus-5"}}),
                turn("m1", "2026-08-06"),
            ]})
            self.assertEqual(cc.scan_directory(d).days["2026-08-06"]["turns"], 1)

    def test_a_turn_that_used_no_tokens_adds_nothing(self):
        silent = json.loads(turn("m2", "2026-08-06", model="<synthetic>", output=0, cache_read=0))
        silent["message"]["usage"].update(input_tokens=0, cache_creation_input_tokens=0)
        with tempfile.TemporaryDirectory() as d:
            write_transcripts(d, {"a.jsonl": [json.dumps(dict(silent, timestamp="2026-08-05T12:00:00.000Z")),
                                              turn("m1", "2026-08-06"), json.dumps(silent)]})
            days = cc.scan_directory(d).days
        self.assertEqual(sorted(days), ["2026-08-06"])
        self.assertEqual((days["2026-08-06"]["turns"], sorted(days["2026-08-06"]["models"])), (1, ["claude-opus-5"]))

    def test_malformed_lines_are_skipped_and_counted(self):
        with tempfile.TemporaryDirectory() as d:
            write_transcripts(d, {"a.jsonl": [
                '{"type":"assistant","message":{"usage":{ BROKEN',
                turn("m1", "2026-08-06"),
            ]})
            result = cc.scan_directory(d)
            self.assertEqual(result.malformed, 1)
            self.assertEqual(result.days["2026-08-06"]["turns"], 1)

    def test_a_count_that_is_not_an_integer_reads_as_zero(self):
        rec = json.loads(turn("m1", "2026-08-06"))
        rec["message"]["usage"].update(input_tokens="1", cache_creation_input_tokens=100.5)
        with tempfile.TemporaryDirectory() as d:
            write_transcripts(d, {"a.jsonl": [json.dumps(rec)]})
            self.assertEqual(tu.model_counts(cc.scan_directory(d).days["2026-08-06"])["claude-opus-5"],
                             {"input": 0, "output": 10, "cache_read": 1000, "cache_write": 0})

    def test_records_of_the_wrong_shape_are_skipped_not_fatal(self):
        def odd(**changes):
            rec = json.loads(turn(changes.pop("msg_id"), "2026-08-06"))
            for path, value in changes.items():
                *parents, leaf = path.split("__")
                target = rec
                for p in parents:
                    target = target[p]
                target[leaf] = value
            return json.dumps(rec)
        with tempfile.TemporaryDirectory() as d:
            write_transcripts(d, {"a.jsonl": [
                json.dumps(["usage"]),
                json.dumps({"type": "assistant", "message": "usage"}),
                odd(msg_id="m9", message__usage=["input_tokens"]),
                turn("m1", "2026-08-06"),
                odd(msg_id="m2", message__id=["m2"]),               # no message id: the uuid stands in,
                odd(msg_id="m2", message__id={"id": "m2"}),         # so its replay counts once
                odd(msg_id="m3", timestamp={"at": "2026-08-06"}),   # on no day
                odd(msg_id="m4", message__model=["claude-opus-5"]),
            ]})
            result = cc.scan_directory(d)
        self.assertEqual(result.malformed, 0)
        day = result.days["2026-08-06"]
        self.assertEqual((day["turns"], {m: c["output"] for m, c in tu.model_counts(day).items()}),
                         (3, {"claude-opus-5": 20, "unknown": 10}))

    def test_non_jsonl_files_are_ignored(self):
        with tempfile.TemporaryDirectory() as d:
            write_transcripts(d, {"a.jsonl": [turn("m1", "2026-08-06")]})
            with open(os.path.join(d, "notes.txt"), "w") as f:
                f.write(turn("m2", "2026-08-06") + "\n")
            self.assertEqual(cc.scan_directory(d).days["2026-08-06"]["turns"], 1)

    def test_sub_agent_transcripts_are_read(self):
        # A sub-agent's turns live in <session>/subagents/, never in the
        # parent's transcript, so leaving them out under-counts the day. A
        # workflow's agents are two folders down, in workflows/<run>/.
        with tempfile.TemporaryDirectory() as d:
            write_transcripts(d, {"s1.jsonl": [turn("m1", "2026-08-06")],
                                  "s2.jsonl": [turn("m5", "2026-08-06")]})
            write_transcripts(os.path.join(d, "s1", "subagents"), {
                "agent-a1.jsonl": [turn("m2", "2026-08-06", model="claude-sonnet-5", output=7)],
                "agent-a2.jsonl": [turn("m3", "2026-08-07")],
            })
            write_transcripts(os.path.join(d, "s1", "subagents", "workflows", "wf_1"), {
                "agent-w1.jsonl": [turn("m4", "2026-08-08")],
            })
            write_transcripts(os.path.join(d, "s2", "subagents"), {
                "agent-b1.jsonl": [turn("m6", "2026-08-09")],
            })
            days = cc.scan_directory(d).days
        self.assertEqual(sorted(days), ["2026-08-06", "2026-08-07", "2026-08-08", "2026-08-09"])
        self.assertEqual(days["2026-08-06"]["turns"], 3)
        self.assertEqual(tu.model_counts(days["2026-08-06"])["claude-sonnet-5"]["output"], 7)

    def test_a_turn_in_a_parent_and_a_sub_agent_transcript_counts_once(self):
        with tempfile.TemporaryDirectory() as d:
            write_transcripts(d, {"s1.jsonl": [turn("m1", "2026-08-06")]})
            write_transcripts(os.path.join(d, "s1", "subagents"), {
                "agent-a1.jsonl": [turn("m1", "2026-08-06"), turn("m2", "2026-08-06")],
            })
            day = cc.scan_directory(d).days["2026-08-06"]
        self.assertEqual((day["turns"], tu.model_counts(day)["claude-opus-5"]["output"]), (2, 20))

    def test_below_the_top_only_sub_agent_transcripts_are_read(self):
        # A session also keeps tool-results/ and workflows/ (scripts), and a
        # workflow run keeps a journal.jsonl of its steps beside its agents'
        # transcripts. Only agent-*.jsonl under subagents/ is a transcript.
        with tempfile.TemporaryDirectory() as d:
            write_transcripts(d, {"s1.jsonl": [turn("m1", "2026-08-06")]})
            write_transcripts(os.path.join(d, "s1"), {"loose.jsonl": [turn("m2", "2026-08-06")]})
            write_transcripts(os.path.join(d, "s1", "tool-results"), {"agent-t.jsonl": [turn("m3", "2026-08-06")]})
            write_transcripts(os.path.join(d, "s1", "subagents"), {"notes.jsonl": [turn("m4", "2026-08-06")],
                                                                   "agent-a1.txt": [turn("m5", "2026-08-06")]})
            write_transcripts(os.path.join(d, "s1", "subagents", "workflows", "wf_1"),
                              {"journal.jsonl": [turn("m6", "2026-08-06")]})
            self.assertEqual(cc.scan_directory(d).days["2026-08-06"]["turns"], 1)

    def test_a_transcript_gone_before_it_is_read_is_skipped_not_fatal(self):
        # Claude Code deletes old sessions while a scan may be running.
        with tempfile.TemporaryDirectory() as d:
            write_transcripts(d, {"s1.jsonl": [turn("m1", "2026-08-06")]})
            listed = cc.transcripts(d) + [os.path.join(d, "s0", "subagents", "agent-gone.jsonl")]
            real, cc.transcripts = cc.transcripts, lambda directory: listed
            try:
                result = cc.scan_directory(d)
            finally:
                cc.transcripts = real
        self.assertEqual((result.skipped, result.days["2026-08-06"]["turns"]), (1, 1))


TOKENS = 1111       # what every tie_turn and tie_call uses: input 1, output 10, cache read 1000, write 100


def anonymous(record):
    """A turn as Claude Code might write it with no message id, request id or uuid."""
    rec = json.loads(record)
    del rec["uuid"], rec["message"]["id"]
    return json.dumps(rec)


# Each scenario writes a repository's commits and a project directory's
# transcripts, and returns the hashes the test asserts on.
def quiet(repo, d):
    return {"H": quiet_commit_session(repo, d)}


def lifetimes(repo, d):
    return {"H": quiet_commit_session(repo, d, first=tie_turn(
        "msg_t1", "12:00:00", model="claude-opus-5-5", effort="xhigh",
        cache_creation={"ephemeral_5m_input_tokens": 40, "ephemeral_1h_input_tokens": 60}))}


def rewritten(repo, d):
    """The quiet commit, amended after the session: `before` is the hash the
    session saw and "H" the hash it has now, which the amend changed."""
    before = quiet_commit_session(repo, d)
    fx._git(repo, "commit", "-q", "--amend", "--no-edit", date=TIE_DAY + "T12:40:00+00:00")
    return {"H": fx._git(repo, "rev-parse", "HEAD"), "before": before}


def failed_first(repo, d):
    h = make_commit(repo, "Add parser", TIE_DAY + "T12:10:00+00:00")
    write_transcripts(d, {"s1.jsonl": [
        tie_turn("msg_t1", "12:00:00"),
        tie_call("toolu_c0", "12:02:00", 'git commit -q -m "Add parser"'),
        call_result("toolu_c0", TIE_DAY, "12:02:05"),
        tie_turn("msg_t2", "12:05:00"),
        tie_call("toolu_c1", "12:09:58", 'git commit -q -m "Add parser"'),
        call_result("toolu_c1", TIE_DAY, "12:10:01"),
    ]})
    return {"H": h}


def no_result(repo, d):
    h = make_commit(repo, "Add parser", TIE_DAY + "T12:10:00+00:00")
    write_transcripts(d, {"s1.jsonl": [
        tie_turn("msg_t1", "12:00:00"),
        tie_turn("msg_t2", "12:05:00"),
        tie_call("toolu_c1", "12:09:58", 'git commit -q -m "Add parser"'),
        tie_turn("msg_t4", "12:20:00"),
    ]})
    return {"H": h}


def day_before(repo, d):
    h = make_commit(repo, "Add parser", "2026-11-21T00:10:00+00:00")
    write_transcripts(d, {"s1.jsonl": [
        tie_turn("msg_t1", "23:50:00"),
        tie_turn("msg_t2", "00:05:00", date="2026-11-21"),
        tie_call("toolu_c1", "00:09:58", 'git commit -q -m "Add parser"', date="2026-11-21"),
        call_result("toolu_c1", "2026-11-21", "00:10:01"),
    ]})
    return {"H": h}


def sub_agent(repo, d):
    h = quiet_commit_session(repo, d)
    write_transcripts(os.path.join(d, "s1", "subagents"), {"agent-a.jsonl": [
        tie_turn("msg_u1", "12:03:00", model="claude-haiku-5-5", effort=ABSENT)]})
    return {"H": h}


def two_sessions(repo, d):
    # The other session's turns fall between this one's, so only the
    # sessions tell them apart.
    h = quiet_commit_session(repo, d)
    write_transcripts(d, {"s2.jsonl": [tie_turn("msg_s2a", "12:01:00"), tie_turn("msg_s2b", "12:06:00")]})
    return {"H": h}


def resumed(repo, d, names=("a", "b")):
    hx = make_commit(repo, "Add parser", TIE_DAY + "T12:10:00+00:00")
    hy = make_commit(repo, "Fix lexer", TIE_DAY + "T12:30:00+00:00")
    first = [
        tie_turn("msg_t1", "12:00:00"),
        tie_call("toolu_c1", "12:09:58", 'git commit -q -m "Add parser"'),
        call_result("toolu_c1", TIE_DAY, "12:10:01"),
        tie_turn("msg_t2", "12:11:00"),
    ]
    write_transcripts(d, {names[0] + ".jsonl": first, names[1] + ".jsonl": first + [
        tie_turn("msg_t3", "12:20:00"),
        tie_call("toolu_c2", "12:29:58", 'git commit -q -m "Fix lexer"'),
        call_result("toolu_c2", TIE_DAY, "12:30:01"),
    ]})
    return {"HX": hx, "HY": hy}


def resumed_read_first(repo, d):
    return resumed(repo, d, names=("b", "a"))


def several(repo, d):
    hx = make_commit(repo, "Add parser", TIE_DAY + "T12:10:00+00:00")
    hy = make_commit(repo, "Fix lexer", TIE_DAY + "T12:10:00+00:00")
    write_transcripts(d, {"s1.jsonl": [
        tie_turn("msg_t1", "12:00:00"),
        tie_turn("msg_t2", "12:05:00"),
        tie_call("toolu_c1", "12:09:58", 'git commit -q -m "Add parser" && git commit -q -m "Fix lexer"'),
        call_result("toolu_c1", TIE_DAY, "12:10:01"),
    ]})
    return {"HX": hx, "HY": hy}


def several_lifetimes(repo, d):
    """`several`, with a first turn whose 100 cache writes are 51 five-minute
    and 49 one-hour: shared out counter by counter, the earlier commit would
    get 50 writes and 26 + 25 lifetimes. The call's own turn runs at another
    effort, so the first turn's bucket in each commit is its share alone."""
    hx = make_commit(repo, "Add parser", TIE_DAY + "T12:10:00+00:00")
    hy = make_commit(repo, "Fix lexer", TIE_DAY + "T12:10:00+00:00")
    write_transcripts(d, {"s1.jsonl": [
        tie_turn("msg_t1", "12:00:00", cache_creation={"ephemeral_5m_input_tokens": 51,
                                                       "ephemeral_1h_input_tokens": 49}),
        tie_call("toolu_c1", "12:09:58", 'git commit -q -m "Add parser" && git commit -q -m "Fix lexer"',
                 effort="low"),
        call_result("toolu_c1", TIE_DAY, "12:10:01"),
    ]})
    return {"HX": hx, "HY": hy}


def no_ids(repo, d):
    h = make_commit(repo, "Add parser", TIE_DAY + "T12:10:00+00:00")
    write_transcripts(d, {
        "s1.jsonl": [anonymous(tie_turn("x", "12:00:00")),
                     tie_call("toolu_c1", "12:09:58", 'git commit -q -m "Add parser"'),
                     call_result("toolu_c1", TIE_DAY, "12:10:01")],
        "s2.jsonl": [anonymous(tie_turn("y", "12:01:00"))],
    })
    return {"H": h}


class TestClaudeCodeTies(unittest.TestCase):
    """A commit made in a session carries, in the archive, the tokens of the
    session's turns that led to it."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.repo = make_repo(os.path.join(self.tmp, "MyApp"))
        self.d = os.path.join(self.tmp, "projects", "MyApp")

    def scan(self, scenario):
        """The scenario's hashes and the days a scan of it finds."""
        hashes = scenario(self.repo, self.d)
        return hashes, cc.scan_directories([self.d], repo=self.repo).days

    def test_a_quiet_commit_takes_the_turns_since_the_last_one(self):
        hashes, days = self.scan(quiet)
        day = days[TIE_DAY]
        entry = day["commits"][hashes["H"]]
        self.assertEqual(entry["at"], 1795176600)
        self.assertEqual(tu.source_total(entry), 3 * TOKENS)            # t1, t2 and the turn that issued the call
        self.assertEqual(tu.source_total(day), 4 * TOKENS)              # t4 is counted and tied to nothing
        self.assertEqual(list(entry["models"]["claude-sonnet-5-5"]), ["high"])
        self.assertEqual(list(day["commits"]), [hashes["H"]])

    def test_tied_tokens_keep_their_own_model_effort_and_lifetimes(self):
        hashes, days = self.scan(lifetimes)
        b = days[TIE_DAY]["commits"][hashes["H"]]["models"]["claude-opus-5-5"]["xhigh"]
        self.assertEqual((b["cache_write"], b["write_5m"], b["write_1h"]), (100, 40, 60))
        self.assertNotIn("turns", b)

    def test_the_tie_holds_after_the_commit_is_rewritten(self):
        hashes, days = self.scan(rewritten)
        self.assertNotEqual(hashes["before"], hashes["H"])                  # the amend did change the hash
        self.assertEqual(list(days[TIE_DAY]["commits"]), [hashes["H"]])     # and the tie is under the new one only
        self.assertEqual(tu.source_total(days[TIE_DAY]["commits"][hashes["H"]]), 3 * TOKENS)

    def test_a_failed_commit_carries_its_turns_to_the_one_that_worked(self):
        hashes, days = self.scan(failed_first)
        day = days[TIE_DAY]
        self.assertEqual(list(day["commits"]), [hashes["H"]])
        self.assertEqual(tu.source_total(day["commits"][hashes["H"]]), tu.source_total(day))
        self.assertEqual(tu.source_total(day), 4 * TOKENS)

    def test_a_call_with_no_result_is_not_a_commit(self):
        _hashes, days = self.scan(no_result)
        day = days[TIE_DAY]
        self.assertNotIn("commits", day)
        self.assertEqual(tu.source_total(day), 4 * TOKENS)

    def test_work_begun_the_day_before_is_filed_under_both_days(self):
        hashes, days = self.scan(day_before)
        self.assertEqual(tu.source_total(days["2026-11-20"]["commits"][hashes["H"]]), TOKENS)
        self.assertEqual(tu.source_total(days["2026-11-21"]["commits"][hashes["H"]]), 2 * TOKENS)

    def test_a_sub_agents_turns_join_its_sessions_timeline(self):
        hashes, days = self.scan(sub_agent)
        entry = days[TIE_DAY]["commits"][hashes["H"]]
        self.assertIn("unrecorded", entry["models"]["claude-haiku-5-5"])
        self.assertEqual(tu.source_total(entry), 4 * TOKENS)

    def test_a_session_that_never_commits_ties_nothing(self):
        hashes, days = self.scan(two_sessions)
        day = days[TIE_DAY]
        self.assertEqual(tu.source_total(day) - tu.source_total(day["commits"][hashes["H"]]), 3 * TOKENS)

    def test_a_resumed_session_ties_the_tail_it_replays(self):
        for scenario in (resumed, resumed_read_first):
            with self.subTest(read_first=scenario.__name__):
                with tempfile.TemporaryDirectory() as tmp:
                    repo, d = make_repo(os.path.join(tmp, "MyApp")), os.path.join(tmp, "projects")
                    hashes = scenario(repo, d)
                    day = cc.scan_directories([d], repo=repo).days[TIE_DAY]
                self.assertEqual(tu.source_total(day["commits"][hashes["HX"]]), 2 * TOKENS)   # t1, c1's turn
                self.assertEqual(tu.source_total(day["commits"][hashes["HY"]]), 3 * TOKENS)   # t2, t3, c2's turn
                self.assertEqual(tu.source_total(day), 5 * TOKENS)                            # replays once

    def test_several_commits_from_one_command_share_its_tokens(self):
        # Each turn is split on its own (556 + 555), the odd token going to
        # the earlier commit by (author time, hash).
        hashes, days = self.scan(several)
        tied = days[TIE_DAY]["commits"]
        self.assertEqual(sorted(tied), sorted(hashes.values()))
        self.assertEqual(tu.source_total(tied[min(hashes.values())]), 1668)
        self.assertEqual(tu.source_total(tied[max(hashes.values())]), 1665)
        self.assertEqual(sum(tu.source_total(e) for e in tied.values()), 3 * TOKENS)

    def test_a_split_turn_s_lifetimes_never_exceed_each_commit_s_cache_writes(self):
        hashes, days = self.scan(several_lifetimes)
        day = days[TIE_DAY]
        parts = [day["commits"][h]["models"]["claude-sonnet-5-5"]["high"] for h in hashes.values()]
        for part in parts:
            self.assertLessEqual(part["write_5m"] + part["write_1h"], part["cache_write"], part)
        # The four counters are still shared out exactly.
        bucket = day["models"]["claude-sonnet-5-5"]["high"]
        for k in tu.COUNTERS:
            self.assertEqual(sum(part[k] for part in parts), bucket[k], k)
        self.assertEqual(sum(tu.source_total(day["commits"][h]) for h in hashes.values()), 2 * TOKENS)

    def test_a_commit_copied_to_another_branch_is_tied_whole_under_one_hash(self):
        # The call names the commit, or reads its message from a file.
        for command in ('git commit -q -m "Add parser"', "git commit -q -F msg"):
            with self.subTest(command=command):
                with tempfile.TemporaryDirectory() as tmp:
                    repo, d = make_repo(os.path.join(tmp, "MyApp")), os.path.join(tmp, "projects")
                    parent = make_commit(repo, "Start", TIE_DAY + "T11:00:00+00:00")
                    h = make_commit(repo, "Add parser", TIE_DAY + "T12:10:00+00:00")
                    fx._git(repo, "checkout", "-q", "-b", "other", parent)
                    fx._git(repo, "cherry-pick", h, date=TIE_DAY + "T12:40:00+00:00")
                    copy = fx._git(repo, "rev-parse", "HEAD")
                    # The premise: two hashes of one author time and subject, both on a ref.
                    self.assertNotEqual(copy, h)
                    self.assertEqual(fx._git(repo, "log", "-1", "--format=%at%n%s", copy),
                                     fx._git(repo, "log", "-1", "--format=%at%n%s", h))
                    self.assertEqual(sum(c.subject == "Add parser" for c in ties.repo_commits(repo)), 2)
                    write_transcripts(d, {"s1.jsonl": [
                        tie_turn("msg_t1", "12:00:00"),
                        tie_turn("msg_t2", "12:05:00"),
                        tie_call("toolu_c1", "12:09:58", command),
                        call_result("toolu_c1", TIE_DAY, "12:10:01"),
                    ]})
                    tied = cc.scan_directories([d], repo=repo).days[TIE_DAY].get("commits", {})
                self.assertEqual(list(tied), [min(h, copy)])
                self.assertEqual(tu.source_total(tied[min(h, copy)]), 3 * TOKENS)

    def test_a_turn_with_no_id_is_tied_in_its_own_session_only(self):
        hashes, days = self.scan(no_ids)
        day = days[TIE_DAY]
        self.assertEqual(day["turns"], 3)
        self.assertEqual(tu.source_total(day["commits"][hashes["H"]]), 2 * TOKENS)

    def test_a_commit_call_outside_its_folder_s_days_is_not_an_event(self):
        # The turns before midnight are the folder's; the call after it is not.
        day_before(self.repo, self.d)
        open_days = cc.scan_directories([self.d], repo=self.repo).days
        self.assertIn("commits", open_days["2026-11-20"])
        days = cc.scan_directories([(self.d, None, "2026-11-20")], repo=self.repo).days
        self.assertEqual(list(days), ["2026-11-20"])
        self.assertNotIn("commits", days["2026-11-20"])

    def test_no_repository_means_the_same_totals_and_no_ties(self):
        resumed(self.repo, self.d)
        write_transcripts(os.path.join(self.d, "b", "subagents"), {"agent-a.jsonl": [
            tie_turn("msg_u1", "12:15:00", model="claude-haiku-5-5")]})
        with_repo = cc.scan_directories([self.d], repo=self.repo).days
        self.assertTrue(any("commits" in v for v in with_repo.values()))
        for other in (None, tempfile.mkdtemp(dir=self.tmp), os.path.join(self.d, "absent")):
            with self.subTest(repo=other):
                days = cc.scan_directories([self.d], repo=other).days
                self.assertEqual({k: (v["turns"], v["models"]) for k, v in days.items()},
                                 {k: (v["turns"], v["models"]) for k, v in with_repo.items()})
                self.assertFalse(any("commits" in v for v in days.values()))

    def test_no_commit_call_means_git_is_never_asked(self):
        write_transcripts(self.d, {"s1.jsonl": [tie_turn("msg_t1", "12:00:00"), tie_turn("msg_t2", "12:05:00")]})
        with mock.patch("clocwork.ties.repo_commits") as asked:
            cc.scan_directories([self.d], repo=self.repo)
        asked.assert_not_called()

    def test_git_is_asked_once_from_the_day_before_the_first_commit_call(self):
        day_before(self.repo, self.d)
        write_transcripts(self.d, {"s2.jsonl": [
            tie_call("toolu_c9", "09:00:00", 'git commit -q -m "Later"', date="2026-11-23"),
            call_result("toolu_c9", "2026-11-23", "09:00:01")]})
        with mock.patch("clocwork.ties.repo_commits", return_value=[]) as asked:
            cc.scan_directories([self.d], repo=self.repo)
        asked.assert_called_once_with(self.repo, since="2026-11-20")

    def test_a_timestamp_at_the_calendar_s_edge_never_stops_the_scan(self):
        # The day before the first call cannot be named at either edge: on the
        # first day there is none, and an offset can carry the moment out of
        # the calendar altogether. Git is then asked for the whole log.
        def stamped(record, stamp):
            rec = json.loads(record)
            rec["timestamp"] = stamp
            return json.dumps(rec)
        make_commit(self.repo, "Add parser", TIE_DAY + "T12:10:00+00:00")
        for stamp in ("0001-01-01T00:00:00Z", "0001-01-01T00:00:00+05:00", "9999-12-31T23:59:59-05:00"):
            with self.subTest(stamp=stamp):
                d = os.path.join(self.tmp, "edge", stamp)
                write_transcripts(d, {"s1.jsonl": [
                    stamped(tie_call("toolu_c1", "00:00:00", 'git commit -q -m "Add parser"'), stamp),
                    stamped(call_result("toolu_c1", TIE_DAY, "00:00:01"), stamp),
                    tie_turn("msg_t1", "12:00:00"),
                ]})
                without = cc.scan_directories([d]).days
                with mock.patch("clocwork.ties.repo_commits", wraps=ties.repo_commits) as asked:
                    days = cc.scan_directories([d], repo=self.repo).days
                asked.assert_called_once_with(self.repo, since=None)
                self.assertEqual({k: (v["turns"], v["models"]) for k, v in days.items()},
                                 {k: (v["turns"], v["models"]) for k, v in without.items()})
                self.assertEqual(sum(v["turns"] for v in days.values()), 2)

    def test_a_call_written_twice_before_its_result_keeps_its_earliest_start(self):
        # Two copies of one call, half a minute apart, then its result. The
        # commit falls between them, so only the earlier start brackets it,
        # whichever copy the file holds first.
        early = tie_call("toolu_c1", "12:09:00", 'git commit -q -m "Add parser"', msg_id="msg_a")
        late = tie_call("toolu_c1", "12:09:30", 'git commit -q -m "Add parser"', msg_id="msg_b")
        h = make_commit(self.repo, "Add parser", TIE_DAY + "T12:09:10+00:00")
        for order in ((early, late), (late, early)):
            with self.subTest(first=json.loads(order[0])["timestamp"]):
                d = os.path.join(self.tmp, "twice", json.loads(order[0])["timestamp"])
                write_transcripts(d, {"s1.jsonl": [
                    tie_turn("msg_t1", "12:00:00"), *order, call_result("toolu_c1", TIE_DAY, "12:10:01")]})
                tied = cc.scan_directories([d], repo=self.repo).days[TIE_DAY].get("commits", {})
                self.assertEqual(list(tied), [h])
                self.assertEqual(tu.source_total(tied[h]), 3 * TOKENS)

    def test_tied_tokens_never_exceed_the_record(self):
        for scenario in (quiet, lifetimes, rewritten, failed_first, day_before, sub_agent, two_sessions,
                         resumed, resumed_read_first, several, several_lifetimes, no_ids):
            with self.subTest(scenario=scenario.__name__):
                with tempfile.TemporaryDirectory() as tmp:
                    repo, d = make_repo(os.path.join(tmp, "MyApp")), os.path.join(tmp, "projects")
                    scenario(repo, d)
                    days = cc.scan_directories([d], repo=repo).days
                self.assertTrue(any(day.get("commits") for day in days.values()))
                for day in days.values():
                    tied = {}
                    for entry in day.get("commits", {}).values():
                        for model, effort, bucket in tu.buckets(entry):
                            for k in tu.COUNTERS + tu.WRITES:
                                tied[model, effort, k] = tied.get((model, effort, k), 0) + bucket.get(k, 0)
                    for (model, effort, k), n in tied.items():
                        self.assertLessEqual(n, day["models"][model][effort].get(k, 0), (model, effort, k))


if __name__ == "__main__":
    unittest.main()
