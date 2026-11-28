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
"""

import json
import os
import re

from clocwork import tokens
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
    that other work. They are read as one, with one set of message ids.
    """
    for home in homes:
        windows, listed = [], set()
        for entry in [{"path": repo, "since": None, "until": None}, *session_paths]:
            directory = transcript_dir(entry["path"], home)
            if directory is not None and directory not in listed:
                listed.add(directory)
                windows.append((directory, entry.get("since"), entry.get("until")))
        if windows:
            return scan_directories(windows)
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


def scan_directories(directories):
    """Per-day token totals, in a bucket per model and effort, for every
    transcript in `directories`, each turn counted once across all of them.
    An item is a directory, or (directory, since, until): only turns on those
    UTC days, inclusive, count from it, and a bound of None is open.

    A turn's effort is the record's own "effort", and a turn without a usable
    one is filed as unrecorded. Where the turn splits its cache writes by
    lifetime (usage "cache_creation"), the bucket also holds the parts."""
    days = {}
    seen = set()
    malformed = skipped = 0
    windows = [d if isinstance(d, tuple) else (d, None, None) for d in directories]

    for path, since, until in ((p, since, until) for directory, since, until in windows
                               for p in transcripts(directory)):
        try:
            with open(path, errors="replace") as f:
                for line in f:
                    # Cheap prefilter: most lines are user turns, tool results and
                    # attachments. Parsing only the candidates keeps a full scan of
                    # a ~1 GB directory under two seconds.
                    if '"usage"' not in line:
                        continue
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        malformed += 1
                        continue
                    # A line of another shape is skipped, and an id, model or
                    # timestamp of the wrong type is read as missing.
                    if not isinstance(rec, dict) or rec.get("type") != "assistant":
                        continue
                    msg = rec.get("message")
                    usage = msg.get("usage") if isinstance(msg, dict) else None
                    if not usage or not isinstance(usage, dict):
                        continue
                    date = tokens.day(rec.get("timestamp"))
                    # Outside its folder's days, a turn is someone else's; it
                    # is left unseen so an in-window copy still counts.
                    if not date or (since and date < since) or (until and date > until):
                        continue
                    key = tokens.text(msg.get("id")) or tokens.text(rec.get("requestId")) or tokens.text(rec.get("uuid"))
                    if key is not None:
                        if key in seen:
                            continue            # a replayed turn from a resumed session
                        seen.add(key)
                    counts = tokens.additive(
                        usage.get("input_tokens"), usage.get("output_tokens"),
                        usage.get("cache_read_input_tokens"), usage.get("cache_creation_input_tokens"))
                    # A turn that used no tokens, such as the "<synthetic>" turns
                    # Claude Code writes, is not a response.
                    if any(counts.values()):
                        # The cache writes' lifetimes, where the turn splits them.
                        # Anything else under "cache_creation" says nothing.
                        split = usage.get("cache_creation")
                        if isinstance(split, dict):
                            counts.update(tokens.writes(
                                counts["cache_write"], split.get("ephemeral_5m_input_tokens"),
                                split.get("ephemeral_1h_input_tokens")))
                        # The record's own effort; record() reads a value that is
                        # not a name as unrecorded.
                        tokens.record(days, date, msg.get("model"), counts, effort=rec.get("effort"))

        except OSError:
            skipped += 1        # deleted after listing, or not readable

    return tokens.ScanResult(days, malformed, skipped)
