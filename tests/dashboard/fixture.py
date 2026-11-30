"""Write a synthetic clocwork workspace for the dashboard tests.

Usage: python3 tests/dashboard/fixture.py <workspace-dir> [--no-tokens | --sources | --crowded]

--no-tokens writes the workspace a repository never worked on with an agent
whose logs are read produces: the tokens block analyse.py emits when there is
no archive, and zero tokens on every commit. The page must then show nothing
about tokens.

--sources writes a workspace measured from three agents' logs. Claude Code is
as in the default. Codex CLI covers the commits credited to Codex, which
replace the Claude Fable 5.1 ones. Gemini CLI's tokens, from a single day,
land on no commit, because no commit credits Gemini. On some days Claude Code
measured and Codex CLI estimated, so the day's total is an estimate while the
Claude commits' shares are measured.

--crowded adds a first appearance every week for the history's last quarter
of a year, labelled with long names, so their labels on the main chart would
cover each other if nothing moved them apart.

Deterministic: the same numbers every run, so the checks in tests/dashboard
can reason about the data they are given. Shaped like a real
full_commit_data.json: 520 commits so the 500-row cap is exercised, three
languages, five agents including the merge category and one with no fixed
colour (only the commits of an agent whose logs were read carry tokens), measured and estimated token days,
commit bodies for the expander, and a GitHub remote for the links.
When analyse.py changes the output shape, change this file in the same commit.
"""
import json
import os
import random
import sys
from datetime import date, timedelta

# The label a merge carries is the analysis's own, so a rename there reaches
# the page this fixture feeds.
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "src"))
from clocwork.analyse import MISC  # noqa: E402
from clocwork.attribution import label  # noqa: E402

LANGS = ["Swift", "Markdown", "Python"]
AGENTS = [None, None, "Claude Opus 4.6", "Claude Fable 5.1", "Copilot"]
TYPES = ("code", "comment", "blank")
# Message vocabulary; "font" is what tests/dashboard/test_table.js searches for.
WORDS = ["layout", "font", "sync", "reminder", "widget", "font size", "colour"]
REMOTE = "https://github.com/example/fixture"
# The agent-name prefix each source's tokens belong to, and its label.
LABELS = {"Claude": "Claude Code", "Codex": "Codex CLI"}


def matrix(rng, scale):
    return [rng.randint(0, scale), rng.randint(0, scale // 3), rng.randint(0, scale // 4),
            rng.randint(0, scale // 8), rng.randint(0, scale // 6), rng.randint(0, scale // 10)]


# What analyse.token_summary returns when the token archive is empty.
NO_TOKENS = {
    "method": 3, "measured_total": 0, "measured_days": 0, "estimated_total": 0, "lifetime_total": 0, "ratio": 0.0,
    "energy_kwh": 0.0, "co2_kg": 0.0, "cost_usd": 0.0, "lifetime_cost_usd": 0.0, "unpriced_tokens": 0,
    "unpriced_estimated_tokens": 0, "tied_tokens": 0, "tied_commits": 0,
    "cache_read_share": 0.0, "output_per_line": 0, "coverage_start": None, "per_day": [], "sources": [],
    "by_model": [], "unmeasured_agent_commits": 0, "unmeasured_agents": [],
}

# Each source's rows of the table of tokens by model and effort, as parts of the source's totals: (model, effort,
# part of its measured tokens, part of those whose effort is estimated, part of its estimated tokens, part of its
# measured tokens that counted turns cover, dollars a million tokens). Claude Code's Opus 4.1 row is wholly
# estimated, and its Haiku row, whose cache writes no effort recorded, has no turns, as if converted from an older
# archive. Gemini CLI records no effort.
MODEL_ROWS = {
    "claude-code": [("claude-fable-5-1", "high", 0.45, 0.1, 0.35, 0.9, 2.5),
                    ("claude-fable-5-1", "xhigh", 0.2, 0.0, 0.15, 0.95, 2.5),
                    ("claude-opus-4-6", "high", 0.3, 0.2, 0.25, 0.8, 4.0),
                    ("claude-haiku-4-5-20251001", "unrecorded", 0.05, 0.0, 0.05, 0.0, 0.8),
                    ("claude-opus-4-1-20250805", "medium", 0.0, 0.0, 0.2, 0.0, 12.0)],
    "codex": [("gpt-5.6-terra", "high", 0.7, 0.05, 0.7, 1.0, 3.0),
              ("gpt-5.6-terra", "medium", 0.3, 0.0, 0.3, 1.0, 3.0)],
    "gemini": [("gemini-3.5-flash", "unrecorded", 1.0, 0.0, 0.0, 1.0, 0.5)],
}
TOKENS_PER_TURN = 45_000


def apportion(total, parts):
    """`total` in whole numbers at `parts`, the remainder to the largest part, so that they add up to it."""
    counts = [int(total * part) for part in parts]
    counts[parts.index(max(parts))] += total - sum(counts)
    return counts


def model_rows(entries, cost):
    """The tokens block's by_model rows for the sources in `entries`, as analyse.by_model writes them: each
    source's measured and estimated totals divided at MODEL_ROWS, and costs that add up to `cost`, to rounding."""
    rows = []
    for entry in entries:
        table = MODEL_ROWS[entry["key"]]
        measured = apportion(entry["measured_total"], [r[2] for r in table])
        estimated = apportion(entry["estimated_total"], [r[4] for r in table])
        found = []
        for (model, effort, _, effort_part, _, turn_part, usd), tokens, guessed in zip(table, measured, estimated):
            turn_tokens = int(tokens * turn_part)
            found.append({"source": entry["key"], "label": label(model), "model": model, "effort": effort,
                          "tokens": tokens, "effort_estimated": int(tokens * effort_part), "estimated": guessed,
                          "turns": turn_tokens // TOKENS_PER_TURN, "turn_tokens": turn_tokens,
                          "cost_usd": (tokens + guessed) * usd / 1e6})
        rows += sorted(found, key=lambda r: (-(r["tokens"] + r["estimated"]), r["model"], r["effort"]))
    scale = cost / sum(r["cost_usd"] for r in rows)
    for r in rows:
        r["cost_usd"] = round(r["cost_usd"] * scale, 4)
    return rows


def source(key, label, rows, ratio, top_model):
    """One entry of the tokens block's sources list, as analyse.source_summary writes it."""
    measured = [r for r in rows if r[2] == "m"]
    return {"key": key, "label": label, "measured_total": sum(r[1] for r in measured),
            "measured_days": len(measured), "estimated_total": sum(r[1] for r in rows if r[2] == "e"),
            "ratio": ratio, "coverage_start": measured[0][0] if measured else None,
            "top_model": top_model, "per_day": rows}


def combine(*series):
    """The combined per_day: summed by date, measured only when every share was."""
    combined = {}
    for rows in series:
        for d, tokens, kind in rows:
            total, kinds = combined.get(d, (0, set()))
            combined[d] = (total + tokens, kinds | {kind})
    return [[d, total, "m" if kinds == {"m"} else "e"] for d, (total, kinds) in sorted(combined.items())]


# Agents that first appear a week apart in the crowded variant; they make no
# commits of their own, as only the first-appearance labels need them.
CROWDED = ["Claude Opus 4.7 (1M)", "Claude Sonnet 4.6", "Claude Opus 4.8 (1M)", "Claude Opus 4.8",
           "Claude Fable 5", "Claude Sonnet 5", "Claude Opus 5 (1M)", "Claude Opus 5",
           "Claude Haiku 4.5", "Gemini Code Assist", "Cursor", "Devin"]


def build(tokens=True, sources=False, crowded=False):
    rng = random.Random(20260915)
    start = date(2025, 1, 1)
    commits, running, running_tests = [], {}, {}
    for i in range(520):
        day = start + timedelta(days=i // 2)
        is_merge = i % 40 == 39
        agent = MISC if is_merge else (AGENTS[i % len(AGENTS)] if i > 60 else None)
        if sources and agent == "Claude Fable 5.1":
            agent = "Codex"
        # Half of Copilot's slots go to an agent the page has no fixed colour
        # for (an [agents].extra name), so its fallback colour is drawn too.
        if agent == "Copilot" and i % 2:
            agent = "MyBot"
        lines, tests = {}, {}
        if not is_merge:
            for lang in LANGS:
                if rng.random() < 0.6:
                    row = matrix(rng, 200 if lang == "Swift" else 40)
                    lines[lang] = row
                    if rng.random() < 0.3:
                        tests[lang] = [v // 3 for v in row]
        for target, m in ((running, lines), (running_tests, tests)):
            for lang, row in m.items():
                t = target.setdefault(lang, {k: 0 for k in TYPES})
                for k, name in enumerate(TYPES):
                    t[name] += row[2 * k] - row[2 * k + 1]
        commits.append({
            "index": i, "hash": f"{i:07x}", "full_hash": f"{i:040x}", "date": day.isoformat(),
            "datetime": day.isoformat() + "T10:00:00+00:00",
            "message": f"Merge pull request #{i} from example/branch-{i}" if is_merge else f"Change {i}: adjust {WORDS[i % len(WORDS)]}",
            "body": f"Body of change {i}\n\nCo-Authored-By: {agent} <a@b>" if agent and not is_merge and i % 3 == 0 else "",
            "agent": agent, "is_merge": is_merge, "status": "merge" if is_merge else "ok",
            "lines": lines, "test_lines": tests, "tokens": 0, "token_kind": "", "tokens_tied": 0, "cost_usd": 0.0,
        })
    # Each merge is pull request #i and brought in the ten commits before it,
    # so some commits sit in no pull request and most pull requests hold both
    # human and agent commits; every tenth squash-merge subject names its own.
    for c in commits:
        c["pr"] = None
    for c in commits:
        if c["is_merge"]:
            for member in commits[max(0, c["index"] - 10):c["index"] + 1]:
                if member["pr"] is None:
                    member["pr"] = c["index"]
    for c in commits:
        if not c["is_merge"] and c["index"] % 50 == 25:
            c["message"] += f" (#{c['index']})"
            c["pr"] = c["index"]
    # Who wrote what exists at HEAD: each author's net lines of every type,
    # as if nothing anyone wrote was later rewritten by someone else, plus a
    # few lines from before the history (a shallow clone's boundary).
    at_head = {}
    for c in commits:
        who = c["agent"] or "human"
        at_head[who] = at_head.get(who, 0) + sum(v[2 * k] - v[2 * k + 1] for v in c["lines"].values() for k in range(3))
    lines_at_head = {"human": at_head.pop("human", 0), "unattributed": 7,
                     "by_agent": {a: n for a, n in sorted(at_head.items()) if n}}
    lines_at_head["total"] = lines_at_head["human"] + sum(lines_at_head["by_agent"].values()) + 7
    first = {}
    for c in commits:
        if c["agent"] and c["agent"] != MISC and c["agent"] not in first:
            first[c["agent"]] = {"date": c["date"], "hash": c["hash"], "index": c["index"], "message": c["message"]}
    if crowded:
        last = date.fromisoformat(commits[-1]["date"])
        for n, agent in enumerate(CROWDED):
            day = (last - timedelta(weeks=len(CROWDED) - n)).isoformat()
            index = next(c["index"] for c in commits if c["date"] >= day)
            first[agent] = {"date": day, "hash": f"{index:07x}", "index": index + n / 100, "message": "crowded"}
    days = sorted({c["date"] for c in commits if c["date"] >= first[min(first, key=lambda a: first[a]["index"])]["date"]})
    cut = len(days) // 2
    claude = [[d, 12_000_000 if i % 2 else 5_000_000, "m" if i >= cut else "e"] for i, d in enumerate(days)]
    entries = [source("claude-code", "Claude Code", claude, 812.5, "claude-fable-5-1")]
    shares = {"Claude": (claude, 3)}           # agent prefix -> (its source's days, commits per day to split by)
    per_day, ratio = claude, 812.5
    if sources:
        codex = [[d, 3_000_000, "m" if i >= cut + 30 else "e"] for i, d in enumerate(days) if i % 3 == 0]
        gemini = [[days[-1], 2_000_000, "m"]]
        entries += [source("codex", "Codex CLI", codex, 406.0, "gpt-5.6-terra"),
                    source("gemini", "Gemini CLI", gemini, 0.0, "gemini-3.5-flash")]
        shares["Codex"] = (codex, 2)
        per_day, ratio = combine(claude, codex, gemini), 700.0
    for prefix, (rows, parts) in shares.items():
        by_day = {d: (t, k) for d, t, k in rows}
        for c in commits:
            if c["agent"] and c["agent"].startswith(prefix) and c["date"] in by_day:
                tokens_of_day, kind = by_day[c["date"]]
                c["tokens"], c["token_kind"] = tokens_of_day // parts, kind
    # About $2.50 a million tokens; every seventh measured commit has a quarter
    # of its tokens tied to it by the archive.
    for c in commits:
        if c["tokens"]:
            c["cost_usd"] = round(c["tokens"] * 2.5e-6, 4)
            if c["token_kind"] == "m" and c["index"] % 7 == 0:
                c["tokens_tied"] = c["tokens"] // 4
    measured_dates = sorted({r[0] for e in entries for r in e["per_day"] if r[2] == "m"})
    zero = {lang: {k: 0 for k in TYPES} for lang in LANGS}
    # HEAD holds 7 more Swift code lines than the history sums to, so the page's
    # reconciliation note has something to show (reconciliation = running - head).
    head = json.loads(json.dumps(running))
    head["Swift"]["code"] += 7
    reconciliation = json.loads(json.dumps(zero))
    reconciliation["Swift"]["code"] = -7
    # git's own count of the commits is the same seven lines short of the
    # tree: a merge holds them, so nothing is left unexplained.
    expected_drift = {lang: 0 for lang in LANGS if lang != "Other"}
    expected_drift["Swift"] = -7
    ai_commits = [c for c in commits if c["agent"] and c["agent"] != MISC]
    # With the archive only the commits of agents without logs lack a figure;
    # without it, every agent's do.
    unmeasured = [c for c in ai_commits if not c["agent"].startswith(tuple(shares))] if tokens else ai_commits
    unmeasured_names = sorted({next((LABELS[p] for p in LABELS if c["agent"].startswith(p)), c["agent"])
                               for c in unmeasured})
    if not tokens:
        for c in commits:
            c["tokens"], c["token_kind"], c["tokens_tied"], c["cost_usd"] = 0, "", 0, 0.0
    tied = [c["tokens_tied"] for c in commits if c["tokens_tied"]]
    measured = sum(e["measured_total"] for e in entries)
    estimated = sum(e["estimated_total"] for e in entries)
    lifetime_cost = 9876.0
    return {
        "languages": LANGS, "commits": commits, "first_appearances": first,
        "summary": {
            "total_commits": len(commits), "ai_assisted_commits": len(ai_commits),
            "human_only_commits": sum(1 for c in commits if not c["agent"]),
            "misc_commits": sum(1 for c in commits if c["agent"] == MISC),
            "first_date": commits[0]["date"], "last_date": commits[-1]["date"],
            "repo_url": REMOTE,
            "analysed_by": {"version": "0.0.0", "commit": None},
            "head_snapshot": {"all": head, "tests": running_tests},
            "lines_at_head": lines_at_head,
            "running_totals": {"all": running, "tests": running_tests},
            "reconciliation": reconciliation, "mapping_check": zero, "expected_drift": expected_drift,
            "unmeasured_commits": 0, "pending_commits": 0,
            "tokens": {
                "method": 3, "measured_total": measured, "measured_days": len(measured_dates),
                "estimated_total": estimated, "lifetime_total": measured + estimated, "ratio": ratio,
                "energy_kwh": 1234.5, "co2_kg": 493.8, "cost_usd": 4321.0, "lifetime_cost_usd": lifetime_cost,
                "unpriced_tokens": 0, "unpriced_estimated_tokens": 0,
                "tied_tokens": sum(tied), "tied_commits": len(tied),
                "cache_read_share": 0.913, "output_per_line": 42,
                "coverage_start": measured_dates[0], "per_day": per_day, "sources": entries,
                "by_model": model_rows(entries, lifetime_cost),
                "unmeasured_agent_commits": len(unmeasured), "unmeasured_agents": unmeasured_names,
            } if tokens else dict(NO_TOKENS, unmeasured_agent_commits=len(unmeasured),
                                  unmeasured_agents=unmeasured_names),
        },
    }


def main():
    ws = sys.argv[1]
    flags = sys.argv[2:]
    os.makedirs(ws, exist_ok=True)
    with open(os.path.join(ws, "full_commit_data.json"), "w") as f:
        json.dump(build(tokens="--no-tokens" not in flags, sources="--sources" in flags,
                        crowded="--crowded" in flags), f)
    with open(os.path.join(ws, "clocwork.json"), "w") as f:
        json.dump({"version": "0.1.0", "repo_remote": REMOTE, "repo_path": "/example/fixture",
                   "repo_name": "fixture", "generated": "2026-09-15T00:00:00Z"}, f)
        f.write("\n")


if __name__ == "__main__":
    main()
