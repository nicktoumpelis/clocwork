"""Which commit a tool call made, and which commit a turn led to.

A coding agent makes a commit by running `git commit` in a shell tool call, so
the time the call was recorded and the time its result came back bracket the
moment the commit was made. Those brackets are the only reliable link between
a session and a commit: commits are often made quietly (`git commit -q` prints
no hash) and are often rewritten afterwards (a rebase or an amend changes the
hash and the commit time but keeps the author time). Neither the hash a call
printed nor the commit time can be trusted, so a commit is found by its author
time, which puts it in a call's bracket, and by its subject, which the call's
command shows, where a bracket holds several commits.

This module knows nothing about transcripts: it takes calls as (start, end,
command) in epoch seconds, and sessions as turn and event times, and returns
the commits they resolve to. The one thing it reads is the repository's log.
"""

import re
import subprocess
from bisect import bisect_left, bisect_right
from collections import namedtuple

# A commit's full hash, its author time in epoch seconds, and its subject.
Commit = namedtuple("Commit", "hash at subject")

# Author times are whole seconds and a call's record times are not, so a
# call's bracket is widened by this many seconds at each end.
SLACK = 2
# How much of a commit's subject has to appear in a command to name the commit.
SUBJECT = 40

# `git commit` with commit as git's subcommand: after `git`, only git's own
# options may come before it (`-C <path>`, `-c <name>=<value>`, `--no-pager`,
# `--git-dir=<dir>` and the like), so `git add commit.md` or `git log --grep
# commit` is not a commit. Words are separated by whitespace or a line
# continuation, and an option's value may be quoted, or made of quoted and
# unquoted pieces (`user.name="A B"`).
#
# A command can be very long, and a pattern that backtracks would hang the
# scan, so the text is read one way only: the gap, each piece of a value and
# each option are atomic or possessive, the pieces start with different
# characters, `-C` and the options that take a value always take one, and the
# options are read possessively, so none of them is ever given back to be
# tried another way.
_GAP = r"(?:\s|\\\n)++"
_VALUE = r"""(?:"[^"]*+"|'[^']*+'|[^\s;&|"']++)++"""
_VALUED = r"(?:git-dir|work-tree|namespace|super-prefix|config-env|attr-source)(?![\w-])"
_OPTION = (rf"(?>-[Cc]{_GAP}{_VALUE}"
           rf"|--{_VALUED}(?:={_VALUE}|{_GAP}{_VALUE})"
           rf"|--(?!{_VALUED})[A-Za-z][\w-]*+(?:={_VALUE})?+"
           rf"|-(?![Cc](?![A-Za-z]))[A-Za-z]++)")
# `git` and the options that follow it, read as far as they go.
COMMAND = re.compile(rf"\bgit(?:{_GAP}{_OPTION})*+")
# What has to come next for the command to be a commit.
SUBCOMMAND = re.compile(rf"{_GAP}commit(?![\w.-])")


def is_commit(command):
    """True when the command runs `git commit`, in any position of a pipeline
    or a chain of commands or on any of its lines.

    Each `git` is read with its options, and the search for the next one goes
    on after them rather than from inside them, so the whole command is read
    in time linear in its length. A `git` inside the options (`-C git`) is
    passed over, which loses nothing: read from there, the options that
    follow are the same ones and end in the same place."""
    for found in COMMAND.finditer(command):
        if SUBCOMMAND.match(command, found.end()):
            return True
    return False


def repo_commits(repo, since=None):
    """Every non-merge commit of every ref of the repository, as Commits (each
    carries its hash, its author time and its subject) in no promised order,
    or [] when git cannot run, the path is not a repository or git fails.
    `since` ('YYYY-MM-DD') bounds the log, and git reads it against the
    committer time, not the author time. A rewritten commit's committer time
    is normally later than its author time, so the bound errs towards keeping
    more. A commit whose committer time is earlier than the bound
    (clock skew, an explicit committer date) is missed, and so is not tied."""
    command = ["git", "-C", repo, "log", "--all", "--no-merges", "--format=%H%x09%at%x09%s"]
    if since:
        command.append("--since=%sT00:00:00Z" % since)
    try:
        run = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        return []
    if run.returncode != 0:
        return []
    commits = []
    # Only a newline ends a line: str.splitlines() also breaks at U+2028, a form
    # feed and others, which a commit subject may hold.
    for line in run.stdout.split("\n"):
        # A subject may hold a tab, so only the first two separate fields.
        fields = line.split("\t", 2)
        try:
            commits.append(Commit(fields[0], int(fields[1]), fields[2]))
        except (IndexError, ValueError):
            continue
    return commits


def resolve(calls, commits):
    """The commits each call made: {call id: [Commit]}, with a call that made
    none left out.

    `calls` is {call id: (start, end, command)} in epoch seconds. A commit is
    in a call's bracket when start - SLACK <= its author time <= end + SLACK,
    and the call's command names it when the first SUBJECT characters of its
    subject, if there are any, occur in the command.

    A call whose bracket holds named commits gets all of them, in order of
    author time and then hash. A call with none named gets the one commit of
    its bracket that no call named, when there is exactly one and no other
    such call has the same sole candidate; two calls that could equally have
    made a commit are told apart by nothing, so neither gets it.

    Commits with the same author time and subject are taken as one, under
    the lowest of their hashes, before either pass. They are copies of one
    commit, which every ref lists (a cherry-pick, a rebase whose source ref
    survives, a backup branch), and the author time, which is archived with
    the tie, identifies it whichever hash is kept. Kept apart, they would
    split every turn between them, or, unnamed, be two candidates and lose
    the tie. The accepted cost: two genuinely different commits made in the
    same second with the same subject are one tie.
    """
    copies = {}
    for c in sorted(commits, key=lambda c: c.hash):
        copies.setdefault((c.at, c.subject), c)
    ordered = sorted(copies.values(), key=lambda c: (c.at, c.hash))
    times = [c.at for c in ordered]
    inside = {}
    for call, (start, end, _command) in calls.items():
        inside[call] = ordered[bisect_left(times, start - SLACK):bisect_right(times, end + SLACK)]

    resolved, claimed = {}, set()
    for call, (_start, _end, command) in calls.items():
        named = [c for c in inside[call] if c.subject[:SUBJECT] and c.subject[:SUBJECT] in command]
        if named:
            resolved[call] = named
            claimed.update(c.hash for c in named)

    sole = {}
    for call in calls:
        if call not in resolved:
            unnamed = [c for c in inside[call] if c.hash not in claimed]
            if len(unnamed) == 1:
                sole[call] = unnamed[0]
    wanted = {}
    for commit in sole.values():
        wanted[commit.hash] = wanted.get(commit.hash, 0) + 1
    for call, commit in sole.items():
        if wanted[commit.hash] == 1:
            resolved[call] = [commit]
    return resolved


def tie(sessions, resolved):
    """The commits each turn led to: {turn key: [Commit]}, with a turn that no
    commit followed left out.

    `sessions` is {session: (turns, events)}, `turns` being [(time, turn key)]
    and `events` [(end time, call id)], in any order. In a session, a turn
    leads to the commits of the first resolved event that ends at or after it;
    an event whose call resolved to nothing is passed over, so its turns carry
    forward to the next commit. A turn replayed by several sessions (a fork or
    a resumed session repeats its parent's records) is tied by whichever of
    them reaches a commit first: the smallest (end time, call id) wins.
    """
    tied = {}
    for turns, events in sessions.values():
        following = sorted((end, call) for end, call in events if call in resolved)
        ends = [end for end, _call in following]
        for at, key in turns:
            i = bisect_left(ends, at)
            if i < len(following) and (key not in tied or following[i] < tied[key]):
                tied[key] = following[i]
    return {key: resolved[call] for key, (_end, call) in tied.items()}
