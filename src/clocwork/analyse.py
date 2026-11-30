#!/usr/bin/env python3
"""Analyse every commit in a repository's history: lines per language and type
via cloc, AI agent detection, and token usage from the agent log archive.

The repository, the output path, the cache, the archive and the classification
rules are all inputs; nothing here knows which repository it is measuring.
"""

import json
import math
import os
import re
import subprocess
import sys
import time
from collections import namedtuple

from clocwork import attribution as at
from clocwork import blame as bl
from clocwork import classify as cf
from clocwork import cloc as cl
from clocwork import paths
from clocwork import sources as src
from clocwork import tokens as tu
from clocwork import ui
from clocwork.agents import DEFAULT_AGENTS
from clocwork.config import Config

# Merge commits carry no code of their own, so they are filed under a
# catch-all category rather than being attributed to a human or an AI agent.
MISC = "Misc"


class NoCommits(RuntimeError):
    pass


def is_merge_commit(commit):
    """Merges carry no code of their own: any multi-parent commit, plus GitHub PR merges by subject."""
    return len(commit.get("parents", [])) > 1 or commit["message"].startswith("Merge pull request")


def git(repo, *args):
    result = subprocess.run(["git"] + list(args), capture_output=True, text=True, cwd=repo, env=paths.git_env())
    return result.stdout


# A pull request's number: a GitHub merge commit's subject ("Merge pull
# request #N from ...") or a squash merge's, which ends "(#N)". Other hosts'
# merges and rebase merges leave neither. The page reads subjects the same
# way (MONTHLY.prNumber in template.html).
PR_MERGE = re.compile(r"^Merge pull request #(\d+)\b")
PR_SQUASH = re.compile(r"\(#(\d+)\)\s*$")


def pr_number(subject):
    m = PR_MERGE.match(subject) or PR_SQUASH.search(subject)
    return int(m.group(1)) if m else None


def pr_members(commits):
    """{merge hash: [member hashes]}: the commits each merge on the branch's
    first-parent chain brought in, in history order.

    `commits` are parse_log's, oldest first, the last being the branch tip.
    The chain is walked from the root; each merge's members are what its
    other parents reach that no earlier chain commit did, so the walk is one
    pass over the history. A merge off the chain (main merged into a feature
    branch, a pull request merged into another before that one landed) is a
    member of the chain merge that brought it, and has no members of its own.
    """
    if not commits:
        return {}
    index = {c["hash"]: i for i, c in enumerate(commits)}
    parents = [[index[p] for p in c["parents"] if p in index] for c in commits]
    chain, i = [], len(commits) - 1
    while True:
        chain.append(i)
        if not parents[i]:
            break
        i = parents[i][0]
    seen, members = set(), {}
    for m in reversed(chain):
        found, stack = [], list(parents[m][1:])
        while stack:
            j = stack.pop()
            if j in seen:
                continue
            seen.add(j)
            found.append(j)
            stack.extend(parents[j])
        seen.add(m)
        if len(parents[m]) > 1:
            members[commits[m]["hash"]] = [commits[j]["hash"] for j in sorted(found)]
    return members


def assign_prs(commits, results):
    """Set each result row's "pr": the pull request it belongs to, or None.

    A merge commit's subject names its pull request, and the commits it
    brought in (pr_members) belong to it; a squash merge's subject names its
    own. A member whose own subject names a pull request keeps that one.
    """
    by_hash = {r["full_hash"]: r for r in results}
    for r in results:
        r["pr"] = pr_number(r["message"])
    for merge, members in pr_members(commits).items():
        number = by_hash[merge]["pr"]
        if number is None:
            continue
        for member in members:
            if by_hash[member]["pr"] is None:
                by_hash[member]["pr"] = number


Rename = namedtuple("Rename", "commit old new old_blob new_blob")


def path_history(repo, rev):
    """From one walk of rev's history: every rename of a regular file as a
    Rename (the commit, both names and both blob ids), newest first, with
    git's default rename detection, and every path that was a symlink at
    any point."""
    # -z: NUL after every field and no newline between commits, so names
    # come through as written. Each commit is its hash, then per change
    # ":<modes> <ids> <status>" and its path, or two for a rename or copy.
    # Merges list no changes without -m.
    fields = git(repo, "log", "-M", "--raw", "--no-abbrev", "-z", "--format=%H", rev, "--").split("\0")
    renames, symlinks = [], set()
    commit = None
    i = 0
    while i < len(fields):
        meta = fields[i].lstrip("\n")
        if not meta.startswith(":"):
            commit = meta or commit
            i += 1
            continue
        old_mode, new_mode, old_blob, new_blob, status = meta[1:].split()[:5]
        count = 2 if status[:1] in "RC" else 1
        names = fields[i + 1:i + 1 + count]
        if "120000" in (old_mode, new_mode):
            symlinks.update(names)
        elif status.startswith("R") and len(names) == 2 and old_mode.startswith("100") and new_mode.startswith("100"):
            renames.append(Rename(commit, names[0], names[1], old_blob, new_blob))
        i += 1 + count
    return renames, symlinks


def is_shallow(repo):
    return git(repo, "rev-parse", "--is-shallow-repository").strip() == "true"


def parse_log(repo, branch, agents=DEFAULT_AGENTS):
    """Return every commit reachable from branch, oldest first, with parents, body, numstat and agent.

    The numstat is git's own count of the commit's lines, file by file: a
    rename is a removal and an addition, as cloc's rows have it once a
    language changes, a name outside ASCII is as it is in the tree, not
    quoted (one with a quote, a backslash or a control character still is),
    and a root commit is counted whatever the user's `log.showRoot` says. `files`
    is how many files the commit changes, those with no lines to count too."""
    raw = git(repo, "-c", "core.quotePath=false", "-c", "log.showRoot=true", "log", branch, "--reverse", "--no-renames",
              "--format=COMMIT_START%n%H%n%P%n%aI%n%s%n%b%nCOMMIT_BODY_END", "--numstat", "--")
    commits = []
    current = None
    in_body = False
    body_lines = []
    field_idx = 0

    def finish(c):
        c["body"] = "\n".join(body_lines)
        c["agent"] = agents.detect(c["body"])
        commits.append(c)

    for line in raw.splitlines():
        if line == "COMMIT_START":
            if current is not None:
                finish(current)
            current = {"numstat": [], "files": 0}
            body_lines = []
            in_body = True
            field_idx = 0
            continue
        if current is None:
            continue
        if in_body and field_idx < 4:
            value = line.strip()
            if field_idx == 0:
                current["hash"] = value
            elif field_idx == 1:
                current["parents"] = value.split() if value else []
            elif field_idx == 2:
                current["date"] = value
            elif field_idx == 3:
                current["message"] = value
            field_idx += 1
            continue
        if line == "COMMIT_BODY_END":
            in_body = False
            continue
        if in_body:
            body_lines.append(line)
            continue
        parts = line.split("\t")
        if len(parts) == 3:
            current["files"] += 1
            if parts[0] != "-" and parts[1] != "-":
                current["numstat"].append({"additions": int(parts[0]), "deletions": int(parts[1]), "file": parts[2]})

    if current is not None:
        finish(current)
    return commits


def git_net(numstat, table):
    """{language: net lines} of one commit by git's own count, from its
    numstat. A file nothing counts and one of no known language are left
    out: cloc counts neither, so there is nothing to hold git's lines against."""
    net = {}
    for entry in numstat:
        lang = cf.language_for(entry["file"], table)
        if lang not in (cf.UNCOUNTED, cf.OTHER):
            net[lang] = net.get(lang, 0) + entry["additions"] - entry["deletions"]
    return net


def tree_lines(repo, rev, table):
    """{language: lines} of the tree at rev by git's own count, as git_net counts a commit."""
    raw = git(repo, "-c", "core.quotePath=false", "diff", "--no-renames", "--numstat", cl.EMPTY_TREE, rev, "--")
    numstat = []
    for line in raw.splitlines():
        parts = line.split("\t")
        if len(parts) == 3 and parts[0] != "-":
            numstat.append({"additions": int(parts[0]), "deletions": 0, "file": parts[2]})
    return git_net(numstat, table)


def cloc_net(lines):
    """{language: net lines} of one commit's matrix: added less removed, over every line type."""
    return {lang: sum(row[0::2]) - sum(row[1::2]) for lang, row in lines.items()}


def count_gap(lines, net):
    """{language: cloc's net lines less git's} for one commit, where the
    two differ: `lines` is the commit's matrix and `net` its git_net. They
    agree on nearly every commit cloc counted right: its diff can be a line
    off, and it counts some languages by other rules than git's lines.
    Other is never compared, since git_net leaves it out."""
    counted = cloc_net(lines)
    gap = {lang: counted.get(lang, 0) - net.get(lang, 0) for lang in set(counted) | set(net) if lang != cf.OTHER}
    return {lang: lines for lang, lines in sorted(gap.items()) if lines}


# How much unexplained drift is no warning: one line, or this share of a
# language's lines at the revision when that is more. cloc's diff counts a
# line that holds both code and a comment in both of its passes, so its net
# for a commit can be a line off where such lines change (seen on one commit
# of a large history, where a file's diff rows summed to more lines than the
# file holds); a real miscount, a pass that timed out or files left out, is
# hundreds of lines. The share is a judgement.
DRIFT_NOISE = 1 / 1000


def churn_of(result):
    """Lines added plus removed across every language and line type."""
    return sum(sum(row) for row in result["lines"].values())


def is_ai(result):
    return bool(result["agent"]) and result["agent"] != MISC


def token_day(result):
    """The day a commit meets the token archive on: the UTC date of its
    timestamp. Every agent's usage is archived by UTC day, while a commit's
    `date` is its author's local one, which is a different day for work done
    near midnight. A record without a timestamp falls back to `date`."""
    return tu.day(result.get("datetime")) or result["date"]


def source_churn_by_date(results, source):
    """Lines changed per UTC day (token_day) by the commits whose tokens
    `source` measures."""
    totals = {}
    if source is None:
        return totals
    for r in results:
        d = token_day(r)
        if d and is_ai(r) and src.source_for(r["agent"]) is source:
            totals[d] = totals.get(d, 0) + churn_of(r)
    return totals


# Energy per thousand tokens, by what the model actually had to do.
#
# These four constants are the least certain numbers in this project. Published
# per-token energy figures vary by an order of magnitude between sources, and
# none of them measure an agentic coding workload with million-token contexts,
# which is what this archive contains. They are stated here, in one place, so
# that anyone who disagrees can change them and see what moves.
#
# The relative ordering is on firmer ground than the absolute values: decoding a
# token runs the whole model to produce one output, prefill processes many
# tokens in parallel and so costs far less each, and a cache read skips
# recomputation altogether and is mostly memory traffic.
WH_PER_1K_OUTPUT = 1.0
WH_PER_1K_CACHE_WRITE = 0.1
WH_PER_1K_CACHE_READ = 0.02
WH_PER_1K_INPUT = 0.1          # fresh input is prefill, same as a cache write

# Location-based grid intensity, roughly a mixed US/EU grid. Deliberately not
# the market-based figure cloud providers quote from renewable matching, which
# would put this near zero and say nothing about the electricity actually drawn.
GRID_G_CO2E_PER_KWH = 400

WH_PER_1K = {
    "output": WH_PER_1K_OUTPUT,
    "cache_write": WH_PER_1K_CACHE_WRITE,
    "cache_read": WH_PER_1K_CACHE_READ,
    "input": WH_PER_1K_INPUT,
}


def energy_estimate(counters, measured_total, lifetime_total):
    """Kilowatt-hours and kilograms of CO2e for the lifetime token ceiling.

    Only the archived window records the split between generated, prefilled and
    cached tokens, so that mix is assumed to hold across the estimated era too
    and the lifetime ceiling is divided along it. The result inherits every
    caveat the ceiling carries, and adds its own: see the constants above.
    """
    if not measured_total or not lifetime_total:
        return 0.0, 0.0
    wh = sum(WH_PER_1K[name] * (tokens / measured_total) * lifetime_total / 1000
             for name, tokens in counters.items())
    kwh = wh / 1000
    return kwh, kwh * GRID_G_CO2E_PER_KWH / 1000


# API list prices in US dollars per million tokens, from each vendor's pricing
# page on the date given. Keys are matched as prefixes, longest first, so dated
# ids ('claude-sonnet-4-5-20250929') resolve without a row each; a
# variant whose id extends another's ('gpt-5-mini', 'gemini-2.5-flash-lite')
# needs a row of its own, or it is priced as the shorter id.
#
# Anthropic: platform.claude.com/docs/en/about-claude/pricing, 2026-09-07;
# every Claude row rechecked against the page on 2026-11-28. A point release
# whose id extends its predecessor's needs a row of its own: Opus 5.5 costs
# less than Opus 5, and Fable 5.2 and Mythos 5.2 less than 5.1. The cache is
# read at 0.05x input on Opus 5.5 and Sonnet 5.5, 0.025x on Fable and Mythos
# 5.1 and 5.2, and 0.1x on every other model. Mythos is Fable's
# limited-availability twin and is priced like it.
# The page dates no price change. Sonnet 5.5 read its cache at 0.2 when this
# table was checked on 2026-09-29 and reads it at 0.1 on 2026-11-28; when that
# changed is not published, so its row holds the current price for every archived day.
# Haiku 5.5 is the one model priced by prompt length. Its row is the tier for
# prompts up to 100,000 tokens; the tier above it is not applied, for the
# reason the GPT and Gemini tiers below are not: the archive holds daily sums,
# not request sizes.
# Opus 4 and 4.1 cost three times what 4.5 through 5 do, so each Opus 4.x
# has a row of its own and the bare claude-opus-4 row, which a dated id falls
# back to, is the original's.
# Sonnet 4, 4.5 and 4.6 share one price, and one row.
# A cache write costs 1.25x input for a five-minute lifetime and 2x for a
# one-hour one, on every Claude row. A row's cache_write is the one-hour price;
# price_for derives the five-minute price from the row's input. Claude Code's
# sub-agents write their cache at five minutes and a main session's writes are
# almost all one-hour ones; the archive keeps the split where the log gives it
# (write_5m, write_1h), and cost_estimate prices the writes whose lifetime the
# log does not say at the recorded share, else at the one-hour price. The 1M
# context window carries no premium on Claude 4.6 and later, except on Haiku
# 5.5, whose prompts over 100,000 tokens cost five times as much: its figure
# here is a lower bound where its prompts run past that.
#
# OpenAI: developers.openai.com/api/docs/pricing, standard tier, 2026-09-16.
# Cache writes have a price of their own from GPT-5.6 on; earlier models list
# none and report none, so their rows repeat the input price, as do the cached
# prices of the pro models, which list no caching. gpt-5.6-sol's price is
# promotional "at least through November 21, 2026": check it then.
#
# Google: ai.google.dev/gemini-api/docs/pricing, standard paid tier, text,
# 2026-09-16. The context caching price is the cached-token rate; Gemini CLI
# reports no cache writes, so that column repeats the input price.
#
# GPT-5.5 and GPT-5.4 cost more above 272K tokens of context and the Gemini
# Pro models above 200K. Those tiers are not applied: the archive holds daily
# sums, not request sizes, so every model is priced at its base tier.
PRICE_USD_PER_MTOK = {
    "claude-fable-5-2": {"input": 8.0,   "cache_write": 16.0,   "cache_read": 0.2,    "output": 40.0},
    "claude-fable-5-1": {"input": 10.0,  "cache_write": 20.0,   "cache_read": 0.25,   "output": 50.0},
    "claude-fable-5":   {"input": 10.0,  "cache_write": 20.0,   "cache_read": 1.0,    "output": 50.0},
    "claude-mythos-5-2": {"input": 8.0,  "cache_write": 16.0,   "cache_read": 0.2,    "output": 40.0},
    "claude-mythos-5-1": {"input": 10.0, "cache_write": 20.0,   "cache_read": 0.25,   "output": 50.0},
    "claude-mythos-5":  {"input": 10.0,  "cache_write": 20.0,   "cache_read": 1.0,    "output": 50.0},
    "claude-opus-5-5":  {"input": 4.0,   "cache_write": 8.0,    "cache_read": 0.2,    "output": 20.0},
    "claude-opus-5":    {"input": 5.0,   "cache_write": 10.0,   "cache_read": 0.5,    "output": 25.0},
    "claude-opus-4-8":  {"input": 5.0,   "cache_write": 10.0,   "cache_read": 0.5,    "output": 25.0},
    "claude-opus-4-7":  {"input": 5.0,   "cache_write": 10.0,   "cache_read": 0.5,    "output": 25.0},
    "claude-opus-4-6":  {"input": 5.0,   "cache_write": 10.0,   "cache_read": 0.5,    "output": 25.0},
    "claude-opus-4-5":  {"input": 5.0,   "cache_write": 10.0,   "cache_read": 0.5,    "output": 25.0},
    "claude-opus-4-1":  {"input": 15.0,  "cache_write": 30.0,   "cache_read": 1.5,    "output": 75.0},
    "claude-opus-4":    {"input": 15.0,  "cache_write": 30.0,   "cache_read": 1.5,    "output": 75.0},
    "claude-sonnet-5-5": {"input": 2.0,  "cache_write": 4.0,    "cache_read": 0.1,    "output": 10.0},
    "claude-sonnet-5":  {"input": 2.0,   "cache_write": 4.0,    "cache_read": 0.2,    "output": 10.0},
    "claude-sonnet-4":  {"input": 3.0,   "cache_write": 6.0,    "cache_read": 0.3,    "output": 15.0},
    "claude-haiku-5-5": {"input": 0.1,   "cache_write": 0.2,    "cache_read": 0.01,   "output": 0.5},
    "claude-haiku-4-5": {"input": 1.0,   "cache_write": 2.0,    "cache_read": 0.1,    "output": 5.0},
    "gpt-6-astra":      {"input": 10.0,  "cache_write": 12.5,   "cache_read": 1.0,    "output": 50.0},
    "gpt-5.6-sol":      {"input": 4.0,   "cache_write": 5.0,    "cache_read": 0.4,    "output": 20.0},
    "gpt-5.6-terra":    {"input": 2.0,   "cache_write": 2.5,    "cache_read": 0.2,    "output": 12.0},
    "gpt-5.6-luna":     {"input": 0.2,   "cache_write": 0.25,   "cache_read": 0.02,   "output": 1.2},
    "gpt-5.6-cyber":    {"input": 12.5,  "cache_write": 15.625, "cache_read": 1.25,   "output": 75.0},
    "gpt-5.5":          {"input": 5.0,   "cache_write": 5.0,    "cache_read": 0.5,    "output": 30.0},
    "gpt-5.5-pro":      {"input": 30.0,  "cache_write": 30.0,   "cache_read": 30.0,   "output": 180.0},
    "gpt-5.5-cyber":    {"input": 12.5,  "cache_write": 12.5,   "cache_read": 1.25,   "output": 75.0},
    "gpt-5.4":          {"input": 2.5,   "cache_write": 2.5,    "cache_read": 0.25,   "output": 15.0},
    "gpt-5.4-mini":     {"input": 0.75,  "cache_write": 0.75,   "cache_read": 0.075,  "output": 4.5},
    "gpt-5.4-nano":     {"input": 0.2,   "cache_write": 0.2,    "cache_read": 0.02,   "output": 1.25},
    "gpt-5.4-pro":      {"input": 30.0,  "cache_write": 30.0,   "cache_read": 30.0,   "output": 180.0},
    "gpt-5.3-codex":    {"input": 1.75,  "cache_write": 1.75,   "cache_read": 0.175,  "output": 14.0},
    "gpt-5.2":          {"input": 1.75,  "cache_write": 1.75,   "cache_read": 0.175,  "output": 14.0},
    "gpt-5.2-pro":      {"input": 21.0,  "cache_write": 21.0,   "cache_read": 21.0,   "output": 168.0},
    "gpt-5.1":          {"input": 1.25,  "cache_write": 1.25,   "cache_read": 0.125,  "output": 10.0},
    "gpt-5":            {"input": 1.25,  "cache_write": 1.25,   "cache_read": 0.125,  "output": 10.0},
    "gpt-5-mini":       {"input": 0.25,  "cache_write": 0.25,   "cache_read": 0.025,  "output": 2.0},
    "gpt-5-nano":       {"input": 0.05,  "cache_write": 0.05,   "cache_read": 0.005,  "output": 0.4},
    "gpt-5-pro":        {"input": 15.0,  "cache_write": 15.0,   "cache_read": 15.0,   "output": 120.0},
    "gemini-3.8-flash":      {"input": 0.75, "cache_write": 0.75, "cache_read": 0.075, "output": 3.75},
    "gemini-3.7-flash":      {"input": 0.75, "cache_write": 0.75, "cache_read": 0.075, "output": 3.75},
    "gemini-3.6-flash":      {"input": 0.75, "cache_write": 0.75, "cache_read": 0.075, "output": 3.75},
    "gemini-3.5-flash":      {"input": 1.5,  "cache_write": 1.5,  "cache_read": 0.15,  "output": 9.0},
    "gemini-3.5-flash-lite": {"input": 0.3,  "cache_write": 0.3,  "cache_read": 0.03,  "output": 2.5},
    "gemini-3.1-pro-preview": {"input": 2.0, "cache_write": 2.0,  "cache_read": 0.2,   "output": 12.0},
    "gemini-3.1-flash-lite": {"input": 0.25, "cache_write": 0.25, "cache_read": 0.025, "output": 1.5},
    "gemini-3-flash-preview": {"input": 0.5, "cache_write": 0.5,  "cache_read": 0.05,  "output": 3.0},
    "gemini-2.5-pro":        {"input": 1.25, "cache_write": 1.25, "cache_read": 0.125, "output": 10.0},
    "gemini-2.5-flash":      {"input": 0.3,  "cache_write": 0.3,  "cache_read": 0.03,  "output": 2.5},
    "gemini-2.5-flash-lite": {"input": 0.1,  "cache_write": 0.1,  "cache_read": 0.01,  "output": 0.4},
}

# What a five-minute cache write costs, as a multiple of the input price, on
# every Claude model (a one-hour write costs twice the input, the cache_write
# of a row).
ANTHROPIC_WRITE_5M = 1.25

# List prices already announced to change: {row key: [(first day, row), ...]},
# oldest first. Each archived day is priced at the row in force on it.
PRICE_CHANGES = {
    key: [("2027-01-01", {"input": 1.5, "cache_write": 1.5, "cache_read": 0.15, "output": 7.5})]
    for key in ("gemini-3.6-flash", "gemini-3.7-flash", "gemini-3.8-flash")
}


# An id that extends a row's with one of these words names another model
# ('gpt-5.1-codex-mini' is not 'gpt-5.1'), whose price the table does not know.
VARIANT_WORDS = {"mini", "nano", "pro", "lite", "max", "codex", "spark", "cyber", "flash",
                 "image", "audio", "native", "tts", "live", "transcribe"}


# Bedrock's vendor, after an optional inference region: 'anthropic.' or
# 'us.anthropic.'. A bare id's first dot follows a digit ('gpt-5.5'), never a
# word alone.
BEDROCK_PREFIX = re.compile(r"^(?:[a-z]+(?:-[a-z]+)?\.)?[a-z]+\.(?=[a-z])")
# A colon is a router's price marker (':free', ':thinking') unless it is the
# minor part of Bedrock's version tail ('-v1:0').
BEDROCK_VERSION = re.compile(r"-v\d+:\d+$")
# Claude Code's model alias for the 1M context window, if an id ever carries it.
CONTEXT_ALIAS = re.compile(r"\[1m\]$", re.IGNORECASE)


def price_id(model):
    """The bare model id a provider's spelling names, for the price lookup
    only; the archive keeps the id as the agent wrote it.

    A path keeps its last part ('openrouter/openai/gpt-5.5', 'models/…',
    Vertex's 'publishers/google/models/…'), Bedrock's vendor and region go
    ('us.anthropic.claude-…'; its '-v1:0' suffix stays, a tail the prefix
    rule accepts), as does Vertex's '@version'. A Claude id written with a dotted
    version ('claude-opus-4.1', as OpenRouter does) takes the hyphens of
    Anthropic's own. The 1M context alias ('claude-opus-4-6[1m]') goes: the
    pricing page lists no separate rate for the window on the Claude 4.6 and
    later models it comes with at standard pricing, Haiku 5.5 apart. That
    model's own tier for prompts over 100,000 tokens is priced by prompt
    length, not by alias, and is not applied either (see the price table's
    comment). A router's ':free' or ':thinking' suffix stays: it names
    another price, so the id stays unpriced, as does any other bracketed
    suffix.
    """
    bare = BEDROCK_PREFIX.sub("", CONTEXT_ALIAS.sub("", model.rsplit("/", 1)[-1].split("@", 1)[0]))
    return bare.replace(".", "-") if bare.startswith("claude-") else bare


def family(model):
    """The id of a model before its version, as price_id spells it: the text up
    to its first digit, without the hyphen that led to it. 'claude-opus-5-5',
    'claude-opus-4-8' and Bedrock's 'us.anthropic.claude-opus-4-1-…' are all
    'claude-opus'."""
    return re.split(r"[0-9]", price_id(model), maxsplit=1)[0].rstrip("-")


def price_key(model):
    """The key of the price table's row a model id resolves to, or None when
    the table does not know the model. No date is involved: a scheduled price
    change (PRICE_CHANGES) alters what the row costs, not which row it is.

    The longest key that is the id, or that the id continues after a hyphen,
    wins, unless what follows holds a variant word (VARIANT_WORDS). An id with
    a router's colon suffix (':free') has no row."""
    # Checked on the last path part as written, before price_id drops an
    # '@version' that a suffix may follow, and before the prefix rule, which
    # would read the suffix as a dated tail.
    if ":" in BEDROCK_VERSION.sub("", model.rsplit("/", 1)[-1]):
        return None
    model = price_id(model)
    for key in sorted(PRICE_USD_PER_MTOK, key=len, reverse=True):
        if model == key or (model.startswith(key + "-")
                            and not VARIANT_WORDS.intersection(model[len(key) + 1:].split("-"))):
            return key
    return None


def price_for(model, date=""):
    """The price row for a model id on a date ('YYYY-MM-DD'), or None when
    the table does not know the model. Without a date, the table's row.

    The row is a copy: the stored rows keep their four prices, and the copy
    adds "cache_write_5m", what a cache write that lives five minutes costs.
    That is ANTHROPIC_WRITE_5M times the input price on a Claude row, and the
    row's one cache_write price on every other, which has no shorter lifetime.
    """
    key = price_key(model)
    if key is None:
        return None
    row = PRICE_USD_PER_MTOK[key]
    for since, later in PRICE_CHANGES.get(key, ()):
        if date >= since:
            row = later
    five_minutes = row["input"] * ANTHROPIC_WRITE_5M if key.startswith("claude-") else row["cache_write"]
    return {**row, "cache_write_5m": five_minutes}


def five_minute_shares(archive_days):
    """A function from a model id to the share of its cache writes that live
    five minutes, as the archive's recorded writes say.

    The share is by tokens: the 5-minute writes recorded over the 5-minute
    and 1-hour ones, across every day and effort given. A model with none
    recorded takes the share of its family (claude-opus for claude-opus-4-8),
    and a family with none the share of everything recorded, which is 0 when
    nothing is. A model the archive does not hold at all falls through the
    same way. Ids are compared as price_id spells them, so one model's
    spellings count as one.
    """
    per_model, by_family, overall = {}, {}, [0, 0]
    for day in archive_days.values():
        for model, _, bucket in tu.buckets(day):
            recorded = (bucket.get("write_5m", 0), bucket.get("write_1h", 0))
            for totals in (per_model.setdefault(price_id(model), [0, 0]),
                           by_family.setdefault(family(model), [0, 0]), overall):
                totals[0] += recorded[0]
                totals[1] += recorded[1]

    def share(model):
        for totals in (per_model.get(price_id(model), (0, 0)), by_family.get(family(model), (0, 0)), overall):
            if totals[0] + totals[1]:
                return totals[0] / (totals[0] + totals[1])
        return 0.0
    return share


def counts_cost(model, counts, date, share):
    """What one model's `counts` cost in US dollars at the row in force on
    `date`, or None when the table does not know the model.

    `counts` holds the four counters and may hold the cache-write lifetimes
    (WRITES). Each recorded lifetime costs its own price; the writes whose
    lifetime was not recorded are divided at `share`, the fraction of them
    taken to live five minutes, and the rest cost the one-hour price.
    """
    price = price_for(model, date)
    if price is None:
        return None
    short, hour = counts.get("write_5m", 0), counts.get("write_1h", 0)
    unsaid = max(0, counts["cache_write"] - short - hour)
    return (sum(counts[name] * price[name] for name in ("input", "output", "cache_read"))
            + (short + share * unsaid) * price["cache_write_5m"]
            + (hour + (1 - share) * unsaid) * price["cache_write"]) / 1_000_000


def cost_estimate(archive_days):
    """Measured usage priced per model and counter at API list prices, in US
    dollars, plus the tokens of any model the table does not know, which are
    left out of the figure rather than priced at a guess.

    A bucket's cache writes cost each recorded lifetime at its own price. The
    part whose lifetime the log did not say is split at the share of recorded
    writes that live five minutes (five_minute_shares), so a bucket recorded
    in part has only its other part divided. The days and their buckets are
    summed in order, so the figure is the same whatever order the archive
    holds them in.
    """
    share = five_minute_shares(archive_days)
    usd, unpriced = 0.0, 0
    for date in sorted(archive_days):
        for model, _, bucket in sorted(tu.buckets(archive_days[date]), key=lambda found: found[:2]):
            cost = counts_cost(model, bucket, date, share(model))
            if cost is None:
                unpriced += tu.bucket_total(bucket)
            else:
                usd += cost
    return {"measured_usd": usd, "unpriced_tokens": unpriced}


def source_keys(archive_days):
    """Every source in the archive: the registry's order first, then any key
    this version does not know, alphabetically."""
    present = {key for day in archive_days.values() for key in day}
    known = [s.KEY for s in src.SOURCES if s.KEY in present]
    return known + sorted(present - set(known))


def source_entries(archive_days):
    """Each source's archived records by date, {key: {date: record}}, in
    source_keys order."""
    return {key: {date: day[key] for date, day in archive_days.items() if key in day}
            for key in source_keys(archive_days)}


def source_summary(key, entries, churn, estimates):
    """One source's measured and estimated tokens per day.

    `entries` are the source's archived records by date, `churn` the lines its
    agents changed by date and `estimates` the tokens its agents' commits were
    estimated at by date, for the days it measured nothing on (estimated_by_day).
    A date with a record is measured. A date with no record but with an
    estimate of at least one token, once rounded, is estimated. Anything else
    is left out, which keeps human work, and work by agents this source did
    not measure, unpriced. The ratio is the source's measured tokens over the
    lines its agents changed on the days it measured.
    """
    module = src.by_key(key)
    measured_total = sum(tu.source_total(e) for e in entries.values())
    covered = sum(churn.get(date, 0) for date in entries)
    ratio = measured_total / covered if covered else 0.0

    per_day, estimated_total = [], 0
    for date in sorted(set(estimates) | set(entries)):
        if date in entries:
            per_day.append([date, tu.source_total(entries[date]), "m"])
            continue
        tokens = round(estimates[date])
        if tokens:
            estimated_total += tokens
            per_day.append([date, tokens, "e"])

    per_model = {}
    for e in entries.values():
        for model, counts in tu.model_counts(e).items():
            per_model[model] = per_model.get(model, 0) + sum(counts.values())

    return {
        "key": key,
        "label": module.LABEL if module else key,
        "measured_total": measured_total,
        "measured_days": len(entries),
        "estimated_total": estimated_total,
        "ratio": ratio,
        "coverage_start": min(entries) if entries else None,
        "top_model": min(per_model, key=lambda m: (-per_model[m], m)) if per_model else None,
        "per_day": per_day,
    }


def records_with_tokens(archive_days):
    """The archive without records that hold no tokens.

    A record of zero measured nothing: it is neither a measured day nor a
    sign that its agent's commits cost nothing. Archives written before the
    readers dropped zero-usage turns hold such Claude Code records, made of
    its "<synthetic>" turns.
    """
    kept = {}
    for date, day in archive_days.items():
        records = {key: entry for key, entry in day.items() if tu.source_total(entry)}
        if records:
            kept[date] = records
    return kept


def history_commits(results):
    """The history's commits as the attribution reads them: each one's index,
    full hash, author time in whole seconds (the archive keeps whole seconds),
    UTC day (token_day), agent, the key of the reader that measures its agent
    (None for a human or merge commit, for an agent no reader measures and for
    a commit with no date, which no day can price) and the lines it changed.
    A result built by hand may lack its index, hash or timestamp: its place
    in the list stands in for the index, and the others read as missing,
    which leaves the commit met by no tie."""
    commits = []
    for position, r in enumerate(results):
        when = tu.epoch(r.get("datetime"))
        day = token_day(r)
        source = src.source_for(r["agent"]) if day and is_ai(r) else None
        commits.append({"index": r.get("index", position), "hash": r.get("full_hash") or "",
                        "at": None if when is None else int(when), "day": day, "agent": r["agent"],
                        "source": source.KEY if source else None, "churn": churn_of(r)})
    return commits


def attribute_tokens(archive_days, results):
    """Every share of the archive's tokens (attribution.attribute) over the
    records that hold tokens, {source key: [Share]}, in source_keys order. A
    key no reader of this version knows is attributed too: its ties land, and
    nothing else does, since no commit's agent is measured by it."""
    commits = history_commits(results)
    return {key: at.attribute(key, entries, commits)
            for key, entries in source_entries(records_with_tokens(archive_days)).items()}


# One cell of one share, priced: the reader's key, the share, the cell's model
# and effort, its counts, and what they cost in dollars, or None for a model
# the price table does not know.
PricedCell = namedtuple("PricedCell", "key share model effort counts usd")


def priced_cells(shares_by_key, archive_days):
    """Every cell of every share attribute_tokens gave `archive_days`, priced
    (counts_cost) at the rows in force on the share's day: the record's date
    for a "t" or "m" share, and the commit's own day for an "e" one. A
    source's five-minute shares (five_minute_shares) divide its cache writes
    whose lifetime was not recorded. Source by source in source_keys order,
    each source's shares in the order given and each share's cells sorted, so
    that a sum over them is the same every run. A list, so that the shares
    are priced once however many figures are read from them."""
    rows = []
    for key, entries in source_entries(records_with_tokens(archive_days)).items():
        fill = five_minute_shares(entries)
        for share in shares_by_key.get(key, ()):
            for model, effort in sorted(share.mix):
                counts = share.mix[(model, effort)]
                rows.append(PricedCell(key, share, model, effort, counts,
                                       counts_cost(model, counts, share.day, fill(model))))
    return rows


def commit_figures(shares_by_key, archive_days, priced=None):
    """Each commit's tokens, by commit index, from the shares attribute_tokens
    gave `archive_days`: the tokens of every share it holds, from every
    source; their kind, "e" only when every share is an estimate; the tokens
    the archive tied to it; and what they cost in dollars, to four places,
    where tokens of a model the table does not know add nothing. `priced` is
    priced_cells of the same shares, made here when not given. A commit that
    holds no share is absent."""
    if priced is None:
        priced = priced_cells(shares_by_key, archive_days)
    held = {}
    for row in priced:
        sums = held.setdefault(row.share.index, {"tokens": 0.0, "kinds": set(), "tied": 0.0, "usd": 0.0})
        tokens = sum(row.counts[k] for k in tu.COUNTERS)
        sums["tokens"] += tokens
        sums["kinds"].add(row.share.kind)
        sums["tied"] += tokens if row.share.kind == "t" else 0.0
        sums["usd"] += 0.0 if row.usd is None else row.usd
    return {index: {"tokens": round(s["tokens"]), "token_kind": "e" if s["kinds"] == {"e"} else "m",
                    "tokens_tied": round(s["tied"]), "cost_usd": round(s["usd"], 4)}
            for index, s in sorted(held.items())}


# What a commit that holds no share carries: commit_figures leaves it out.
NO_FIGURES = {"tokens": 0, "token_kind": "", "tokens_tied": 0, "cost_usd": 0.0}


def estimated_by_day(shares):
    """One source's estimated tokens by the day of the commits they were
    estimated for, {day: tokens}: the totals of its "e" shares, not rounded."""
    days = {}
    for share in shares:
        if share.kind == "e":
            days[share.day] = days.get(share.day, 0.0) + at.total(share.mix)
    return days


def share_totals(priced):
    """What the summary says of the priced cells (priced_cells): what the
    estimated ones cost and how many of their tokens are of models the table
    does not know, and how many tokens the archive tied to commits and how
    many commits hold a tie."""
    estimated_usd, unpriced, tied, tied_commits = 0.0, 0.0, 0.0, set()
    for row in priced:
        tokens = sum(row.counts[k] for k in tu.COUNTERS)
        if row.share.kind == "e":
            if row.usd is None:
                unpriced += tokens
            else:
                estimated_usd += row.usd
        elif row.share.kind == "t":
            tied += tokens
            tied_commits.add(row.share.index)
    return {"estimated_usd": estimated_usd, "unpriced_estimated_tokens": round(unpriced),
            "tied_tokens": round(tied), "tied_commits": len(tied_commits)}


def _shown_parts(model, effort, counts, day, shares, five_minute, usd):
    """One cell (a measured bucket or an estimate's cell) as the table of
    tokens by model and effort shows it: [(effort, tokens, dollars)] for each
    effort its tokens go to (attribution.divide_effort, with an agent's
    `shares`), and whether it stayed whole. A whole cell costs `usd`, what
    it was priced at; each part of a divided one is priced on `day` from its
    own counts, its unsaid cache writes split at `five_minute`, so that the
    parts cost what the cell did. A model the price table does not know
    costs nothing."""
    parts = at.divide_effort(model, effort, counts, shares)
    if set(parts) == {effort}:
        return [(effort, sum(counts[k] for k in tu.COUNTERS), usd or 0.0)], True
    return [(shown, sum(parts[shown][k] for k in tu.COUNTERS),
             counts_cost(model, parts[shown], day, five_minute) or 0.0) for shown in sorted(parts)], False


def _model_row(sums, model, effort):
    return sums.setdefault((model, effort), {"tokens": 0.0, "effort_estimated": 0.0, "estimated": 0.0,
                                             "turns": 0, "turn_tokens": 0.0, "cost_usd": 0.0})


def _add_measured(sums, entries, shares, fill):
    """Add one source's archived buckets (`entries`, {date: record}) into
    the rows' `sums`, in order of date, model and effort."""
    for date in sorted(entries):
        for model, effort, bucket in sorted(tu.buckets(entries[date]), key=lambda found: found[:2]):
            counts = {k: bucket.get(k, 0) for k in at.KEYS}
            parts, whole = _shown_parts(model, effort, counts, date, shares, fill(model),
                                       counts_cost(model, counts, date, fill(model)))
            for shown, tokens, usd in parts:
                row = _model_row(sums, model, shown)
                row["tokens"] += tokens
                row["cost_usd"] += usd
                if shown != effort:
                    row["effort_estimated"] += tokens
                if whole and "turns" in bucket:
                    row["turns"] += bucket["turns"]
                    row["turn_tokens"] += tokens


def _add_estimated(sums, cells, shares, fill):
    """Add the priced cells of one source's estimates into the rows' `sums`,
    in the order given."""
    for cell in cells:
        parts, _ = _shown_parts(cell.model, cell.effort, cell.counts, cell.share.day, shares, fill(cell.model),
                               cell.usd)
        for shown, tokens, usd in parts:
            row = _model_row(sums, cell.model, shown)
            row["estimated"] += tokens
            row["cost_usd"] += usd


def _finished_rows(key, sums):
    """One source's rows from their `sums`: rounded, without the rows of no
    tokens, and the most tokens first."""
    rows = []
    for (model, effort), s in sums.items():
        tokens, estimated = round(s["tokens"]), round(s["estimated"])
        if tokens or estimated:
            rows.append({"source": key, "label": at.label(model), "model": model, "effort": effort,
                         "tokens": tokens, "effort_estimated": round(s["effort_estimated"]), "estimated": estimated,
                         "turns": s["turns"], "turn_tokens": round(s["turn_tokens"]), "cost_usd": s["cost_usd"]})
    return sorted(rows, key=lambda r: (-(r["tokens"] + r["estimated"]), r["model"], r["effort"]))


def by_model(keys, entries_by_key, priced):
    """The rows of the table of tokens by agent, model and effort: one per
    source key of `keys`, model and effort, from each source's archived
    records (`entries_by_key`, {key: {date: record}}) and the priced cells
    of the shares (priced_cells).

    A row's `tokens` are measured: the archive's buckets, whether or not they
    landed on a commit. A bucket of no recorded effort is divided across the
    efforts its source recorded (attribution.effort_shares), and the tokens
    it gives an effort are also that row's `effort_estimated`; what no
    recorded effort divides stays in a row of its own, effort "unrecorded".
    `estimated` holds the estimates for the days nobody measured, their
    cells divided the same way. `turns` and `turn_tokens` are the responses
    of the buckets that counted them and landed whole in the row, and those
    buckets' tokens. `cost_usd` is what the row's tokens cost, measured and
    estimated, each bucket priced as cost_estimate prices it, so the rows'
    costs add up to the lifetime cost, less what a row left out for rounding
    to no tokens cost; the effort has no price, so dividing moves none of it.

    Token counts are rounded once, when a row is finished, so a row's parts
    never exceed its whole; a row of no tokens is left out. Rows are in the
    order of `keys`, then of their tokens measured and estimated, the most
    first, then of model and effort."""
    rows = []
    for key in keys:
        entries = entries_by_key[key]
        shares = at.effort_shares(entries)
        fill = five_minute_shares(entries)
        sums = {}
        _add_measured(sums, entries, shares, fill)
        _add_estimated(sums, [cell for cell in priced if cell.key == key and cell.share.kind == "e"], shares, fill)
        rows.extend(_finished_rows(key, sums))
    return rows


# Which rules produced a tokens block's figures. It is raised when a change
# makes the same archive add up to different numbers, so that the first run
# after it can say what moved: method 2 prices cache writes by their lifetime
# and corrects and adds price rows; method 3 gives each commit the tokens the
# archive ties to it and its models' part of the rest of its day, estimates
# the days nobody measured per agent, model and effort, and prices each
# estimate model by model on its commit's day. An output written before the
# field existed was made under method 1.
METHOD = 3


def token_summary(archive_days, results, shares_by_key=None, priced=None):
    """Measured and estimated token usage per day, per source and in total.

    Each source is summarised on its own and the totals are sums over them. A
    date is measured in the combined series only when every source that
    contributed to it measured it: one estimated share makes the total an
    estimate. Classifying per date rather than against a cut-off means a gap
    inside the archived range - a machine change, a run skipped for six weeks -
    needs no special case.

    `shares_by_key` is what attribute_tokens gives the same archive and
    results, and `priced` is priced_cells of those shares; each is made here
    when not given. The estimates are the "e" shares, and the lifetime cost is
    the measured cost plus what they cost, each priced model by model on its
    commit's day; the measured cost is the archive's. `by_model` is the same
    tokens and cost by agent, model and effort (by_model).
    """
    archive_days = records_with_tokens(archive_days)
    if shares_by_key is None:
        shares_by_key = attribute_tokens(archive_days, results)
    if priced is None:
        priced = priced_cells(shares_by_key, archive_days)
    entries = source_entries(archive_days)
    keys = list(entries)
    churns = {key: source_churn_by_date(results, src.by_key(key)) for key in keys}
    sources = [source_summary(key, entries[key], churns[key], estimated_by_day(shares_by_key.get(key, ())))
               for key in keys]

    combined = {}
    for s in sources:
        for date, tokens, kind in s["per_day"]:
            total, kinds = combined.get(date, (0, set()))
            combined[date] = (total + tokens, kinds | {kind})
    per_day = [[date, total, "m" if kinds == {"m"} else "e"] for date, (total, kinds) in sorted(combined.items())]

    measured_total = sum(s["measured_total"] for s in sources)
    estimated_total = sum(s["estimated_total"] for s in sources)
    lifetime_total = measured_total + estimated_total
    # A source with a rate estimates every commit of its agents that changed
    # a line on a day it did not measure; the blended ratio covers only those
    # sources, so it is the tokens their agents' lines were measured at, not
    # diluted by tokens that land on no commit.
    # Output per line is the output part of that same rate: the rated
    # sources' output over the lines their own agents changed on their own
    # measured days. Human lines on those days, and the tokens of a source
    # whose work lands on no commit, would otherwise dilute or inflate it.
    covered = {key: sum(churns[key].get(date, 0) for date in entries[key]) for key in keys}
    rated = [s for s in sources if s["ratio"]]
    covered_ai = sum(covered[s["key"]] for s in rated)
    rated_output = sum(m["output"] for s in rated for d in entries[s["key"]].values()
                       for m in tu.model_counts(d).values())

    counters = {name: 0 for name in WH_PER_1K}
    energy_kwh = co2_kg = cost_usd = 0.0
    unpriced = 0
    for s in sources:
        e = entries[s["key"]]
        own = {name: sum(m[name] for d in e.values() for m in tu.model_counts(d).values()) for name in WH_PER_1K}
        for name, tokens in own.items():
            counters[name] += tokens
        ceiling = s["measured_total"] + s["estimated_total"]
        kwh, kg = energy_estimate(own, s["measured_total"], ceiling)
        energy_kwh += kwh
        co2_kg += kg
        cost = cost_estimate(e)
        cost_usd += cost["measured_usd"]
        unpriced += cost["unpriced_tokens"]
    unmeasured, unmeasured_names = unmeasured_agents(results, {s["key"] for s in rated})
    shared = share_totals(priced)

    return {
        "method": METHOD,
        "measured_total": measured_total,
        "measured_days": len(archive_days),
        "estimated_total": estimated_total,
        "lifetime_total": lifetime_total,
        "ratio": sum(s["measured_total"] for s in rated) / covered_ai if covered_ai else 0.0,
        "energy_kwh": energy_kwh,
        "co2_kg": co2_kg,
        "cost_usd": cost_usd,
        "lifetime_cost_usd": cost_usd + shared["estimated_usd"],
        "unpriced_tokens": unpriced,
        "unpriced_estimated_tokens": shared["unpriced_estimated_tokens"],
        "tied_tokens": shared["tied_tokens"],
        "tied_commits": shared["tied_commits"],
        "cache_read_share": counters["cache_read"] / measured_total if measured_total else 0.0,
        "output_per_line": round(rated_output / covered_ai) if covered_ai else 0,
        "coverage_start": min(archive_days) if archive_days else None,
        "per_day": per_day,
        "sources": sources,
        "by_model": by_model(keys, entries, priced),
        "unmeasured_agent_commits": unmeasured,
        "unmeasured_agents": unmeasured_names,
    }


def previous_tokens(output_path):
    """The tokens block of the output a run is about to replace, or None when
    there is none to read: no file, one that cannot be read or is not JSON, or
    one without a `summary.tokens` object. It never raises, because a run that
    only wants to compare with the old output must not fail over it."""
    try:
        with open(output_path) as f:
            tokens = json.load(f)["summary"]["tokens"]
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return None
    return tokens if isinstance(tokens, dict) else None


def figure(block, key):
    """A number in a tokens block read from disk, 0 when it is missing or is
    anything but a finite number: an output written by another release, or
    edited by hand, may hold null, text or a count too large for a float, and
    none of those may stop the run that is comparing with it."""
    value = block.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    try:
        return value if math.isfinite(value) else 0
    except OverflowError:
        return 0


def previous_method(block):
    """The method a tokens block read from disk was computed under; one that
    does not say, or says something that is not a number, is method 1."""
    return int(figure(block, "method") or 1)


def review_due(previous, tokens):
    """Whether this run should show the review: when it replaces an output
    computed under an older method, and either that output or the new figures
    hold measured tokens. Two empty archives have nothing to compare, and a
    fresh workspace (`previous` is None) has no before."""
    return (previous is not None and previous_method(previous) < METHOD
            and max(figure(previous, "measured_total"), tokens["measured_total"]) > 0)


def kept_archive(archive_path):
    """The base name of the older archive a save kept beside `archive_path`
    (tokens.kept_copy: token_usage.v2.json), the newest version when there are
    several, or None."""
    folder, base = os.path.split(archive_path)
    root, ext = os.path.splitext(base)
    pattern = re.compile(re.escape(root) + r"\.v(\d+)" + re.escape(ext))
    try:
        names = os.listdir(folder or ".")
    except OSError:
        return None
    found = []
    for name in names:
        match = pattern.fullmatch(name)
        if match:
            found.append((int(match.group(1)), name))
    return max(found)[1] if found else None


def review_rows(previous, tokens, archive_days, kept=None):
    """What the first run after a change of method says about the figures, as
    (label, text) rows: the archive it read, how much of it records the model
    effort and the cache lifetime, how many commits the archive ties tokens to
    and how many tokens those are (a row left out when there are none), the
    estimated tokens, and the three figures that priced it, each before and
    after. The last of those, the measured tokens no price covers, ends with
    the estimated tokens no price covers when there are any.

    `previous` is the old output's tokens block as it was read from disk,
    `tokens` the new one and `archive_days` what the new one was computed
    from; `kept` is the name of the older archive a save kept, if any. A
    figure the old block lacks reads as 0.
    """
    archive_days = records_with_tokens(archive_days)
    total, days = tokens["measured_total"], tokens["measured_days"]
    unit = "day" if days == 1 else "days"
    was = int(figure(previous, "measured_total"))
    archive = f"{days:,} {unit}, {total:,} tokens " + ("(unchanged)" if was == total else f"(was {was:,})")
    if kept:
        version = re.search(r"\.v(\d+)\.", kept)
        which = f"version {version.group(1)}" if version else "older"
        archive += f"; the {which} archive is kept as {kept}"

    effort_days, effort_tokens, cache_writes, lifetimes = set(), 0, 0, 0
    for date, day in archive_days.items():
        for record in day.values():
            for _model, effort, bucket in tu.buckets(record):
                cache_writes += bucket["cache_write"]
                lifetimes += sum(bucket.get(k, 0) for k in tu.WRITES)
                if effort != tu.UNRECORDED:
                    effort_days.add(date)
                    effort_tokens += tu.bucket_total(bucket)
    share = effort_tokens / total if total else 0.0
    effort = f"recorded for {len(effort_days):,} of {days:,} {unit}, {share:.1%} of tokens"
    if cache_writes:
        writes = f"cache lifetime recorded for {lifetimes / cache_writes:.1%} of cache-write tokens"
    else:
        writes = "no cache writes"

    tied, tied_tokens = tokens["tied_commits"], tokens["tied_tokens"]
    commits = []
    if tied or tied_tokens:
        sessions = "its session" if tied == 1 else "their sessions"
        commits = [("commits", f"{tied:,} tied to {sessions}, {tied_tokens:,} tokens")]

    def dollars(key):
        return f"${figure(previous, key):,.2f} -> ${tokens[key]:,.2f}"

    def counted(key):
        return f"{int(figure(previous, key)):,} -> {tokens[key]:,} tokens"

    unpriced = counted("unpriced_tokens")
    if tokens["unpriced_estimated_tokens"] > 0:
        unpriced += f", and {tokens['unpriced_estimated_tokens']:,} estimated"
    return [("archive", archive), ("effort", effort), ("writes", writes)] + commits + [
            ("estimated", counted("estimated_total")), ("measured", dollars("cost_usd")),
            ("lifetime", dollars("lifetime_cost_usd")), ("unpriced", unpriced)]


def unmeasured_agents(results, measured_keys):
    """How many AI-attributed commits no rate can price, and by whom.

    `measured_keys` are the sources with a rate to price their commits at:
    archived tokens on days their agents changed lines. A commit is
    unmeasured when its agent has no source, or its source has no rate: no
    logs for this repository, logs only for days its agents changed nothing,
    or logs that recorded no tokens. Known sources are named by their label,
    so a history of Claude models reads as "Claude Code".

    These are not quite the commits that carry no token figure. A tie gives
    one to the commit it names, one counted here included. And a commit not
    counted here carries none when it changed no lines, or when it was made
    on a measured day whose tokens all went to other commits: tied to them,
    or of models that only other commits of the day credit.
    """
    count, names = 0, set()
    for r in results:
        if not is_ai(r):
            continue
        source = src.source_for(r["agent"])
        if source is None or source.KEY not in measured_keys:
            count += 1
            names.add(source.LABEL if source else r["agent"])
    return count, sorted(names)


def analyse(repo_dir, output_path, cache_path, archive_path, *, config=None, branch=None,
            max_commits=None, jobs=1, report=None):
    """Analyse `repo_dir` into `output_path` (full_commit_data.json).

    `cache_path` is the per-file cloc cache, `archive_path` the token archive
    (read only; absent is normal). `config` supplies the test rules and agent
    table; `branch` defaults to the checked-out branch; `jobs` is how many
    cloc processes measure commits at once. `report` receives the phase's
    details, warnings, result and summary, and, when `output_path` holds an
    output computed under an older token method, the review of what changed.
    """
    report = report or ui.Plain(sys.stdout)
    cl.require_cloc()
    repo_dir = paths.find_repo(repo_dir)
    config = config or Config()
    rules, agents = config.rules, config.agents

    branch = branch or git(repo_dir, "rev-parse", "--abbrev-ref", "HEAD").strip()
    # cloc --git takes a working-tree path in preference to a ref of the same
    # name (a `docs` branch beside a docs/ directory), so every cloc call gets
    # the resolved commit, never the bare name.
    rev = git(repo_dir, "rev-parse", "--verify", "--quiet", f"{branch}^{{commit}}").strip()
    if not rev:
        raise NoCommits(f"{repo_dir} has no commits on {branch}")
    # git log, the path history and cloc's per-file report of the branch all
    # run before the first commit is measured, which is minutes on a long
    # history: say so, or a still live line reads as a hang.
    report.status(f"reading the history of {branch}")
    commits = parse_log(repo_dir, rev, agents)
    if not commits:
        raise NoCommits(f"{repo_dir} has no commits on {branch}")
    if is_shallow(repo_dir):
        report.warn("shallow clone; diffs against absent parents will be wrong")

    report.detail("cache", cache_path)
    report.detail("jobs", f"{jobs} cloc at a time")
    show_ext_table = cl.load_extension_table()
    renames, symlinks = path_history(repo_dir, rev)
    # One per-file report of rev serves the language table here and the
    # snapshot in step 3.
    file_report = cl.by_file_report(repo_dir, rev, symlinks)
    learned = cl.learn_extensions(repo_dir, rev, show_ext_table, file_report)
    table = cl.merge_language_tables(show_ext_table, learned)
    table.update({cf.path_key(path): cf.UNCOUNTED for path in symlinks})
    present = {path for path in file_report if path != "header"}
    # One more cloc run counts both sides of every rename, for the names'
    # languages and for the rows that replace cloc's at a language change.
    try:
        counted = cl.count_blobs(repo_dir, [(r.old_blob, r.old) for r in renames] +
                                 [(r.new_blob, r.new) for r in renames])
        uncounted = False
    except (cl.ClocError, OSError, ValueError) as e:
        report.warn(f"could not count the renamed files ({e}); renames that change language will drift")
        # The table's guess instead: a gone old name without an entry takes
        # the language its new name has, newest first so that a chain
        # resolves, unless that is Other; with no counts to replace them by,
        # cloc's rows stay.
        running, guesses = dict(table), []
        for r in renames:
            guess = cf.language_for(r.new, running)
            guess = None if guess in (cf.OTHER, cf.UNCOUNTED) else guess
            if guess and cf.path_key(r.old) not in running and r.old not in present:
                running[cf.path_key(r.old)] = guess
            guesses.append((None, guess))
        counted, uncounted = guesses + guesses, True
    before, after = counted[:len(renames)], counted[len(renames):]
    renamed_names, changed = cf.rename_plan(
        [(r.old, r.new, before[i][1], after[i][1]) for i, r in enumerate(renames)], table, present)
    table.update(renamed_names)
    if uncounted:
        changed = []
    adjustments = cl.rename_adjustments(
        [(renames[i].commit, renames[i].old, renames[i].new, before[i][0], after[i][0]) for i in changed])
    if renames:
        report.detail("renames", f"{len(renames):,}, {len(changed):,} of them changing language")
    # Single files are learned too, under path keys ("/Makefile"); they are not extensions.
    new_extensions = sorted(ext for ext in learned if ext not in show_ext_table and not ext.startswith("/"))
    if new_extensions:
        report.detail("extensions", f"learned {len(new_extensions)} from {branch}: {', '.join(new_extensions)}")
    cache = cl.Cache(cache_path)
    measure_input = [{"hash": c["hash"], "parent": c["parents"][0] if c["parents"] else None,
                      "is_merge": is_merge_commit(c)} for c in commits]
    # git's own count of each commit, which cloc's is held against below.
    nets = {c["hash"]: git_net(c["numstat"], table) for c in commits if not is_merge_commit(c)}
    if cache.legacy:
        # A row of the previous cache version may hold a miscount (see
        # cloc.Cache). One that agrees with git is kept, unless its commit
        # changes more files than a run takes: the files cloc left out may
        # have gained as many lines as they lost. The rest, and the rows of
        # commits this history does not hold, are measured again.
        files = {c["hash"]: c["files"] for c in commits}
        held = [h for h in nets if h in cache.legacy]
        for h in held:
            if files[h] <= cl.MAX_DIFF_FILES and \
                    not count_gap(cl.classified(h, cache.legacy[h], table, rules, adjustments)[0], nets[h]):
                cache.adopt(h)
        kept = sum(1 for h in held if cache.get(h) is not None)
        report.detail("cache rows", f"{kept:,} of the previous format kept, {len(held) - kept:,} to measure again")
    nonmerge = sum(1 for m in measure_input if not m["is_merge"])
    uncached = sum(1 for m in measure_input if not m["is_merge"] and cache.get(m["hash"]) is None)
    if uncached:
        report.status(f"measuring {uncached:,} new commits with cloc, {jobs} at a time")
    measured = cl.measure_commits(repo_dir, measure_input, cache, table, rules, max_commits=max_commits,
                                  jobs=jobs, report=report, adjustments=adjustments)

    by_lang, by_file_all, by_file_tests = cl.snapshot(repo_dir, rev, table, rules, file_report)

    running_all, running_tests = {}, {}

    def accumulate(target, matrix):
        for lang, row in matrix.items():
            t = target.setdefault(lang, {k: 0 for k in cl.TYPES})
            for i, name in enumerate(cl.TYPES):
                t[name] += row[2 * i] - row[2 * i + 1]

    results = []
    for i, c in enumerate(commits):
        is_merge = is_merge_commit(c)
        if is_merge:
            status, lines, test_lines = "merge", {}, {}
        elif c["hash"] in measured.measured:
            status = "ok"
            lines, test_lines = measured.measured[c["hash"]]
        elif c["hash"] in measured.failed:
            status, lines, test_lines = "failed", {}, {}
        else:
            status, lines, test_lines = "pending", {}, {}
        accumulate(running_all, lines)
        accumulate(running_tests, test_lines)
        results.append({
            "index": i,
            "hash": c["hash"][:7],
            "full_hash": c["hash"],
            "date": c["date"][:10] if c["date"] else "",
            "datetime": c["date"],
            "message": c["message"],
            "body": c["body"].strip(),
            "agent": MISC if is_merge else c["agent"],
            "is_merge": is_merge,
            "status": status,
            "lines": lines,
            "test_lines": test_lines,
        })

    assign_prs(commits, results)

    # Who wrote the lines that exist at rev: one blame per file cloc counted,
    # credited through the commits above. A failure costs the figure, not
    # the run, and the page then falls back to lines added.
    lines_at_head = None
    try:
        blame_cache = bl.Cache(os.path.join(os.path.dirname(cache_path) or ".", "blame_cache.json"))
        started = time.monotonic()
        totals, fresh = bl.lines_at(repo_dir, rev, present, blame_cache, jobs=jobs,
                                    on_start=lambda n: report.status(f"blaming {n:,} files at {branch}, {jobs} at a time"))
        lines_at_head = bl.by_agent(totals, results)
        report.detail("blame", f"{len(present):,} files, {fresh:,} blamed afresh, {len(present) - fresh:,} from cache, "
                               f"{ui.duration(time.monotonic() - started)}")
    except (bl.BlameError, OSError) as e:
        report.warn(f"could not blame the files at {branch} ({e}); the page shows lines added instead")

    seen = set()
    for r in results:
        seen.update(r["lines"])
        seen.update(r["test_lines"])
    languages = sorted(by_lang, key=lambda l: (-by_lang[l]["code"], l))
    languages += sorted(seen - set(languages))

    def diff(a, b):
        return {lang: {t: a.get(lang, {}).get(t, 0) - b.get(lang, {}).get(t, 0) for t in cl.TYPES}
                for lang in languages}

    reconciliation = diff(running_all, by_lang)
    mapping_check = diff(by_file_all, by_lang)

    # How far git's own count of the measured commits is from its count of
    # the tree: the lines a merge carries that no commit does, and a change
    # two branches both made. Drift beyond it is a miscount.
    at_rev = tree_lines(repo_dir, rev, table)
    expected_drift = {lang: -at_rev.get(lang, 0) for lang in languages if lang != cf.OTHER}
    gaps = []
    for r in results:
        if r["status"] == "ok":
            for lang, lines in nets[r["full_hash"]].items():
                if lang in expected_drift:
                    expected_drift[lang] += lines
            gap = count_gap(r["lines"], nets[r["full_hash"]])
            if gap:
                gaps.append((r["hash"], gap))
    # Other has no expected drift, so none to take from its drift: git counts
    # every file of no known language, and cloc only those it knows by content.
    unexplained = {lang: sum(reconciliation[lang].values()) - expected_drift[lang] for lang in expected_drift}

    first_appearances = {}
    for r in results:
        if r["agent"] and r["agent"] != MISC and r["agent"] not in first_appearances:
            first_appearances[r["agent"]] = {"date": r["date"], "hash": r["hash"], "index": r["index"], "message": r["message"]}

    # Read before output_path is written below: the file is what this run's
    # figures are compared with.
    previous = previous_tokens(output_path)
    archive_days = tu.load(archive_path)
    shares = attribute_tokens(archive_days, results)
    priced = priced_cells(shares, archive_days)
    tokens = token_summary(archive_days, results, shares, priced)
    figures = commit_figures(shares, archive_days, priced)
    for r in results:
        r.update(figures.get(r["index"], NO_FIGURES))

    output = {
        "languages": languages,
        "commits": results,
        "first_appearances": first_appearances,
        "summary": {
            "total_commits": len(results),
            "ai_assisted_commits": sum(1 for r in results if r["agent"] and r["agent"] != MISC),
            "human_only_commits": sum(1 for r in results if not r["agent"]),
            "misc_commits": sum(1 for r in results if r["agent"] == MISC),
            "first_date": results[0]["date"],
            "last_date": results[-1]["date"],
            "repo_url": paths.remote_url(repo_dir),
            "analysed_by": paths.build(),
            "head_snapshot": {"all": by_file_all, "tests": by_file_tests},
            "lines_at_head": lines_at_head,
            "running_totals": {"all": running_all, "tests": running_tests},
            "reconciliation": reconciliation,
            "mapping_check": mapping_check,
            "expected_drift": expected_drift,
            "unmeasured_commits": len(measured.failed),
            "pending_commits": len(measured.pending),
            "tokens": tokens,
        },
    }

    with open(output_path, "w") as f:
        json.dump(output, f, indent=2)

    s = output["summary"]
    if s["unmeasured_commits"]:
        report.warn(f"{s['unmeasured_commits']:,} commits could not be measured by cloc")
    if s["pending_commits"]:
        report.warn(f"{s['pending_commits']:,} commits not yet measured (--max-commits cap); rerun to continue")
    rows, warned = [], set()
    for lang in languages:
        snap = by_lang.get(lang, {t: 0 for t in cl.TYPES})
        drift, mapping = reconciliation[lang], mapping_check[lang]
        if any(mapping.values()):
            report.warn(f"mapping mismatch for {lang}: {mapping}")
        beyond = unexplained.get(lang, sum(drift.values()))
        if abs(beyond) > max(1, DRIFT_NOISE * sum(snap.values())):
            warned.add(lang)
        rows.append((lang, f"{snap['code']:,}", f"{snap['comment']:,}", f"{snap['blank']:,}",
                     f"{drift['code']:+} / {drift['comment']:+} / {drift['blank']:+}",
                     f"{unexplained[lang]:+,}" if lang in unexplained else "n/a"))
    if cf.OTHER in warned:
        # Its own words: nothing was taken from its drift, so nothing can be
        # said of merges.
        warned.discard(cf.OTHER)
        report.warn(f"running totals of files in no known language drift from {branch}'s snapshot; "
                    "they are not held against git's count (-v shows the table)")
    if warned:
        report.warn(f"running totals drift from {branch}'s snapshot in {len(warned)} "
                    f"language{'s' if len(warned) > 1 else ''} beyond what its merges account for (-v shows the table)")
        # The commits to look at, the largest differences first, in the
        # languages warned of only: cloc counts some languages by other
        # rules than git's lines, and those commits are not the miscount.
        gaps = [(short, {lang: lines for lang, lines in gap.items() if lang in warned}) for short, gap in gaps]
        gaps = [(short, gap) for short, gap in gaps if gap]
        if gaps:
            gaps.sort(key=lambda found: -max(abs(lines) for lines in found[1].values()))
            named = [f"{short} " + ", ".join(f"{lang} {lines:+,}" for lang, lines in gap.items()) for short, gap in gaps[:5]]
            more = f"; and {len(gaps) - 5:,} more" if len(gaps) > 5 else ""
            report.detail("cloc vs git", "; ".join(named) + more)
    new = uncached - len(measured.failed) - len(measured.pending)
    report.done([f"{len(commits):,} commits on {branch} @ {rev[:7]}"],
                f"{new:,} measured, {nonmerge - uncached:,} from cache")
    report.detail("saved", output_path)
    report.summary(ui.summary_rows(s, first_appearances, branch))
    if review_due(previous, tokens):
        report.review(f"Token review (method {previous_method(previous)} -> {METHOD})",
                      review_rows(previous, tokens, archive_days, kept_archive(archive_path)))
    report.table(f"Lines at {branch}", ("", "code", "comment", "blank", "drift", "unexplained"), rows)
    return output
