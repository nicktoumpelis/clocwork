"""Claude Code: one JSONL transcript per session under
~/.claude/projects/<encoded-repo-path>/, kept for about 30 days.

A sub-agent's turns go to a transcript of its own under the session's
<session-id>/subagents/ folder, never into the session's transcript: an
agent the Task tool starts, at any spawn depth, as
subagents/agent-<id>.jsonl, and an agent a workflow starts as
subagents/workflows/wf_<run>/agent-<id>.jsonl.
Over one repository's last month they held a quarter of the tokens.

Resumed and forked sessions replay earlier turns verbatim into the new
transcript, so every assistant turn is deduplicated by its message id, across
parents and sub-agents alike. On one repository's history that replay accounts
for 22,069 of 40,398 turns: summing without deduplication over-counts by more
than 2x.

A commit made in a session carries the tokens of the turns that led to it.
The agent commits in a Bash tool call: the call's record and its result's
record bracket the moment, and clocwork.ties finds the commit there by author
time. A session is one transcript and its sub-agents' transcripts, and each
of its turns goes to the first commit the session made at or after it. So the
scan reads in two steps: one pass collects every turn and every commit call
with its result, and only then are the turns recorded and the ties added. A
replayed turn is still recorded once, but every copy joins its own session's
timeline, so a resumed session ties the tail of its parent that it repeats. A
tie adds a "commits" view of tokens the record already counts, so the totals
are the same with or without a repository.
"""

import json
import os
import re
from datetime import datetime, timedelta, timezone

from clocwork import ties, tokens
from clocwork.paths import claude_project_dir

KEY = "claude-code"
LABEL = "Claude Code"
# Every name agents.parse_claude_model produces, the unknown version included.
AGENT = re.compile(r"^Claude\b")
# Why a transcript can count as unreadable (tokens.ScanResult.skipped).
SKIPPED = "deleted while the scan ran, or not readable"


def default_homes(env):
    return [os.path.expanduser("~/.claude/projects")]


def transcript_dir(repo, projects_dir):
    """The transcript directory for a repository, or None when it does not exist."""
    directory = os.path.join(projects_dir, claude_project_dir(repo))
    return directory if os.path.isdir(directory) else None


# tokens.archive passes the workspace's session paths (paths.remember_session_paths).
SESSION_PATHS = True


def scan(repo, homes, session_paths=()):
    """The repository's usage from the first home holding its transcripts.

    Claude Code files a session under the directory it was started in, so
    the folders read are the repository's own and those of `session_paths`
    (paths.remember_session_paths): its worktrees, and the paths it had
    before it moved. Each of those counts only the days its entry gives it,
    so a path that belonged to something else before or after cannot add
    that other work. They are read as one, with one set of message ids, and
    their turns are tied to the repository's commits.
    """
    for home in homes:
        windows, listed = [], set()
        for entry in [{"path": repo, "since": None, "until": None}, *session_paths]:
            directory = transcript_dir(entry["path"], home)
            if directory is not None and directory not in listed:
                listed.add(directory)
                windows.append((directory, entry.get("since"), entry.get("until")))
        if windows:
            return scan_directories(windows, repo=repo)
    return None


def transcripts(directory):
    """Every transcript in a project directory: the sessions' own, then each
    session's sub-agents', every agent-*.jsonl at any depth under its
    subagents/ folder. Nothing else below the top level is a transcript: a
    session's tool-results/ and workflows/ folders hold tool output and
    scripts, and a workflow run's journal.jsonl records its steps, not usage.
    A folder that cannot be listed is passed over, as os.walk does."""
    found = [os.path.join(directory, n) for n in sorted(os.listdir(directory)) if n.endswith(".jsonl")]
    for name in sorted(os.listdir(directory)):
        for folder, subfolders, files in os.walk(os.path.join(directory, name, "subagents")):
            subfolders.sort()
            found += [os.path.join(folder, n) for n in sorted(files)
                      if n.startswith("agent-") and n.endswith(".jsonl")]
    return found


def scan_directory(directory):
    """Per-day, per-model token totals for every transcript in `directory`."""
    return scan_directories([directory])


def scan_directories(directories, repo=None):
    """Per-day token totals, in a bucket per model and effort, for every
    transcript in `directories`, each turn counted once across all of them.
    An item is a directory, or (directory, since, until): only turns and
    commit calls on those UTC days, inclusive, count from it, and a bound of
    None is open.

    A turn's effort is the record's own "effort", and a turn without a usable
    one is filed as unrecorded. Where the turn splits its cache writes by
    lifetime (usage "cache_creation"), the bucket also holds the parts.

    With `repo`, each record also ties its turns to the commits they led to
    (its "commits"); the totals are the same with or without it."""
    found = _Collected()
    windows = [d if isinstance(d, tuple) else (d, None, None) for d in directories]
    for directory, since, until in windows:
        for path in transcripts(directory):
            try:
                found.read(path, (directory, _session(directory, path)), since, until)
            except OSError:
                found.skipped += 1      # deleted after listing, or not readable
    return tokens.ScanResult(found.record(repo), found.malformed, found.skipped)


def _session(directory, path):
    """The session a transcript belongs to: its file name, or for a sub-agent's
    transcript the session folder that holds its subagents/."""
    head = os.path.relpath(path, directory).split(os.sep, 1)[0]
    return head[:-len(".jsonl")] if head.endswith(".jsonl") else head


def _commit_calls(message):
    """(call id, command) of every Bash tool call in an assistant message
    that runs `git commit`."""
    content = message.get("content")
    for part in content if isinstance(content, list) else ():
        if isinstance(part, dict) and part.get("type") == "tool_use" and part.get("name") == "Bash":
            call = tokens.text(part.get("id"))
            command = part["input"].get("command") if isinstance(part.get("input"), dict) else None
            if call and isinstance(command, str) and ties.is_commit(command):
                yield call, command


def _results(message):
    """The tool-call id of every tool result in a user message."""
    content = message.get("content")
    for part in content if isinstance(content, list) else ():
        if isinstance(part, dict) and part.get("type") == "tool_result":
            call = tokens.text(part.get("tool_use_id"))
            if call:
                yield call


class _Collected:
    """What one pass over the transcripts finds, before anything is recorded:
    a turn's tokens can only be tied once every session's commit calls are
    known, and a commit call's result can come after any number of turns."""

    def __init__(self):
        # turn key: (date, model, effort, counts) of its first in-window
        # occurrence, in reading order, or None when that used no tokens.
        self.turns = {}
        # session: {turn key: earliest time}, every in-window occurrence's.
        self.timelines = {}
        # call id: (start, end, command) of a commit call that got its result.
        self.calls = {}
        # session: {call id} of the commit calls it holds with their results.
        self.events = {}
        self.malformed = self.skipped = 0

    def read(self, path, session, since, until):
        waiting = {}        # call id: (start, command), this file's calls awaiting a result
        with open(path, errors="replace") as f:
            for line in f:
                # Cheap prefilter: most lines are user turns, tool results and
                # attachments. Parsing only the candidates keeps a full scan of
                # a ~1 GB directory under two seconds. A tool result is parsed
                # only when it may answer a commit call of this file.
                if '"usage"' not in line and not (
                        waiting and '"tool_result"' in line and any(call in line for call in waiting)):
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    self.malformed += 1
                    continue
                # A line of another shape is skipped, and an id, model or
                # timestamp of the wrong type is read as missing.
                if not isinstance(rec, dict) or not isinstance(rec.get("message"), dict):
                    continue
                if rec.get("type") == "assistant":
                    self._assistant(rec, session, since, until, waiting)
                elif rec.get("type") == "user" and waiting:
                    self._result(rec, session, waiting)

    def _assistant(self, rec, session, since, until, waiting):
        msg = rec["message"]
        date = tokens.day(rec.get("timestamp"))
        # Outside its folder's days, a turn or a call is someone else's; a
        # turn is left unseen so an in-window copy still counts.
        if not date or (since and date < since) or (until and date > until):
            return
        at = tokens.epoch(rec.get("timestamp"))
        if at is not None:
            for call, command in _commit_calls(msg):
                # A second copy before the result keeps the earlier start, so
                # it can never shrink the bracket or turn it inside out.
                if call not in waiting or at < waiting[call][0]:
                    waiting[call] = (at, command)
        usage = msg.get("usage")
        if not usage or not isinstance(usage, dict):
            return
        key = tokens.text(msg.get("id")) or tokens.text(rec.get("requestId")) or tokens.text(rec.get("uuid"))
        if key is None:
            # With no id, nothing shows it to be a replay, so it is counted
            # wherever it occurs; a key of its own, shared with no other
            # occurrence, keeps it in this session's timeline only.
            key = object()
        if key not in self.turns:
            self.turns[key] = self._turn(date, msg, usage, rec.get("effort"))
        # Every occurrence takes part in its own session's timeline, a replayed
        # one too: a resumed session ties the tail of its parent it repeats.
        if at is not None and self.turns[key] is not None:
            timeline = self.timelines.setdefault(session, {})
            timeline[key] = min(at, timeline.get(key, at))

    @staticmethod
    def _turn(date, msg, usage, effort):
        counts = tokens.additive(
            usage.get("input_tokens"), usage.get("output_tokens"),
            usage.get("cache_read_input_tokens"), usage.get("cache_creation_input_tokens"))
        # A turn that used no tokens, such as the "<synthetic>" turns Claude
        # Code writes, is not a response.
        if not any(counts.values()):
            return None
        # The cache writes' lifetimes, where the turn splits them. Anything
        # else under "cache_creation" says nothing.
        split = usage.get("cache_creation")
        if isinstance(split, dict):
            counts.update(tokens.writes(
                counts["cache_write"], split.get("ephemeral_5m_input_tokens"),
                split.get("ephemeral_1h_input_tokens")))
        # The record's own effort; record() reads a value that is not a name
        # as unrecorded.
        return date, msg.get("model"), effort, counts

    def _result(self, rec, session, waiting):
        end = tokens.epoch(rec.get("timestamp"))
        for call in _results(rec["message"]):
            if call in waiting:
                start, command = waiting.pop(call)
                if end is not None:
                    # A replayed call is the same call in every session that
                    # holds it; the smallest bracket read keeps the result
                    # independent of the order the files were read in.
                    self.calls[call] = min(self.calls.get(call, (start, end, command)), (start, end, command))
                    self.events.setdefault(session, set()).add(call)

    def record(self, repo):
        """The days: every turn recorded once, and with `repo` its share of
        each commit it led to filed under the turn's own date."""
        days, tied = {}, self._ties(repo)
        for key, turn in self.turns.items():
            if turn is None:
                continue
            date, model, effort, counts = turn
            tokens.record(days, date, model, counts, effort=effort)
            commits = tied.get(key)
            if commits:
                for commit, part in zip(commits, tokens.split_turn(counts, len(commits))):
                    tokens.record_commit(days, date, commit.hash, commit.at, model, part, effort=effort)
        return days

    def _ties(self, repo):
        """{turn key: [Commit]}, empty when there is no repository or no
        commit call, and then git is never run."""
        if repo is None or not self.calls:
            return {}
        first = min(start for start, _end, _command in self.calls.values())
        # A day early: git bounds the log at midnight UTC, and a call's
        # bracket, widened by ties.SLACK, can reach back past the midnight
        # of the day it was recorded on. At the calendar's edges there is no
        # such day to name (the first day has none before it, and an offset
        # can carry a stamp out of the calendar), so git reads the whole log.
        try:
            since = (datetime.fromtimestamp(first, timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d")
        except (ValueError, OverflowError, OSError):
            since = None
        resolved = ties.resolve(self.calls, ties.repo_commits(repo, since=since))
        if not resolved:
            return {}
        sessions = {session: ([(at, key) for key, at in self.timelines.get(session, {}).items()],
                              [(self.calls[call][1], call) for call in calls])
                    for session, calls in self.events.items()}
        return ties.tie(sessions, resolved)
