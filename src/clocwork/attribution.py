"""Which commit gets which archived tokens: the vocabulary of that decision, the decision for measured days, the
estimate for the days nobody measured, and the effort of tokens whose log did not say.

The archive (see tokens.py) keeps what a day's sessions used as a table of counts per model and effort, and the tokens
tied to a commit the same way. This module names the things the rest of the attribution is written in, and decides what
the archive itself settles: on a day an agent's usage was measured, each archived tie is given to the commit it was
spent on (`meet`), and the rest of the day goes to that day's commits by the lines they changed (`measured`). A commit
of a day nobody measured is estimated from the tokens per line the commits giving its agent's name were given on the
measured days, by model, effort and counter, leaning the more on the rate of its family's other names, or every
agent's, the fewer lines those commits changed, or from its family's or every agent's rate alone for a name whose own
commits there were given nothing or that has none there (`profiles`, `estimated`); `attribute` gives both. Tokens of no
recorded effort are divided across the efforts their model, its family or its agent recorded (`effort_shares`,
`divide_effort`), for showing tokens by effort: the effort has no price, so this moves no cost and gives no commit
another token.

A mix is that table: `{(model, effort): {key: count}}`, where every cell holds all of KEYS (the four counters and the
two parts of `cache_write` that a bucket may carry), so that sums and differences need no case for a missing key. A
share is a mix scaled by a factor: the part of a record's mix that one commit is given, made with `add`. It also
names its commit, its kind and the day the tokens were spent on. Shares hold floats and nothing here rounds them.
Every sum is made in a fixed order, so the same inputs give the same shares to the last bit whatever order the
archive's records, their ties and the commits come in.

A model is named by its id in the archive ("claude-opus-4-1-20250805") and by an agent's name in a commit's trailer
("Claude Opus 4.1"); the two are the same model when they give the same family and version.

Everything here is a pure function of its arguments. Nothing reads or writes the archive, and nothing changes an
argument: a function that takes a mix gives its result as a new one, except `add`, which adds into the mix it is
given for the purpose.
"""

import re
from collections import Counter, namedtuple

from clocwork import agents, tokens

KEYS = tokens.COUNTERS + tokens.WRITES

# A rate measured over a few lines says little: one short commit given a long session's tokens would set the rate of
# every older commit of its name. So a name's own rate, and a family's, is blended with its parent's as if the
# parent had been measured over this many more lines: SMALL_SAMPLE_LINES, or SMALL_SAMPLE_SHARE of the lines all the
# reader's measured commits changed when that is more. A rate measured over many more lines than that is nearly its
# own, and one measured over far fewer nearly its parent's. Both figures are a judgement, not a measurement.
SMALL_SAMPLE_LINES = 1000
SMALL_SAMPLE_SHARE = 0.01

# The tokens a commit is given, and the day they were spent on: "t" is what the archive ties to the commit, "m" is
# the commit's part of what a measured day's record holds beyond its ties, and "e" is an estimate for a day nobody
# measured, dated with the commit's own day.
Share = namedtuple("Share", "index kind day mix")

# An id is read from its lower-cased text, so the families are too. A version's numbers are one or two digits not
# followed by another, which keeps a date ("-20250514") from being read as a minor version. Every quantifier is
# bounded and every group is tried at most once per start, so a read costs about the length of the id.
_FAMILIES = agents.CLAUDE_FAMILIES.lower()
_NUMBER = r"([0-9]{1,2})(?![0-9])"
_MINOR = rf"(?:[-.]{_NUMBER})?"
_FAMILY_FIRST = re.compile(rf"claude-({_FAMILIES})-{_NUMBER}{_MINOR}")
_VERSION_FIRST = re.compile(rf"claude-{_NUMBER}{_MINOR}-({_FAMILIES})(?![a-z])")


def mix_of(models):
    """The mix of a record's or a commit entry's `models` mapping ({model: {effort: bucket}}). A key a bucket does
    not hold counts as 0, and its `turns` is not carried: a mix is counts of tokens."""
    return {(model, effort): {k: bucket.get(k, 0) for k in KEYS}
            for model, efforts in models.items() for effort, bucket in efforts.items()}


def add(into, mix, factor=1.0):
    """Add `mix` times `factor` into `into`, making the cells it lacks. `mix` is left as it was."""
    for cell, counts in mix.items():
        target = into.setdefault(cell, {k: 0 for k in KEYS})
        for k in KEYS:
            target[k] += counts[k] * factor


def less(mix, other):
    """`mix` less `other`, as a new mix of the cells of `mix`: each key is the difference, floored at 0."""
    return {cell: {k: max(0, counts[k] - other.get(cell, {}).get(k, 0)) for k in KEYS}
            for cell, counts in mix.items()}


def total(mix):
    """The tokens in a mix: its four counters over every cell. The keys in WRITES are parts of `cache_write`, so
    adding them would count them twice. The cells are summed in order, so the total of a mix does not depend on the
    order its cells were made in."""
    return sum(mix[cell][k] for cell in sorted(mix) for k in tokens.COUNTERS)


def model_of_id(model):
    """The (family, version) of a Claude model id, such as ("opus", "5.5") for "claude-opus-5-5", or None for any
    other id. The id may be a provider's spelling of Anthropic's: a date, a Bedrock prefix, a dotted version and a
    context alias around it are all ignored, and the families may come before the version ("claude-opus-4-1") or
    after it ("claude-3-5-sonnet"). A minor version of 0 is no minor version: "claude-sonnet-4-0" is Sonnet 4."""
    if not isinstance(model, str):
        return None
    text = model.lower()
    found = _FAMILY_FIRST.search(text)
    if found:
        family, major, minor = found.groups()
    else:
        found = _VERSION_FIRST.search(text)
        if not found:
            return None
        major, minor, family = found.groups()
    return family, major if minor in (None, "0") else f"{major}.{minor}"


def model_of_agent(agent):
    """The (family, version) of the Claude model a trailer's agent name gives ("Claude Opus 5.5 (1M)"), or None for
    any other agent and for a Claude whose model the trailer does not say. It reads a name as agents.py spells it, so
    the two agree on what a Claude name is. As in an id, a minor version of 0 is dropped: "Claude Sonnet 4.0" is
    Sonnet 4."""
    if not isinstance(agent, str):
        return None
    found = agents.MODEL_FAMILY_FIRST.match(agent)
    if found:
        family, version = found.group(1), found.group(2)
    else:
        found = agents.MODEL_VERSION_FIRST.match(agent)
        if not found:
            return None
        version, family = found.group(1), found.group(2)
    major, _, minor = version.partition(".")
    return family.lower(), major if minor == "0" else version


def id_of_agent(agent):
    """The id the price table knows the model of a trailer's agent by ("claude-opus-4-7" for "Claude Opus 4.7"), or
    None when the agent names no Claude model."""
    read = model_of_agent(agent)
    return None if read is None else f"claude-{read[0]}-{read[1].replace('.', '-')}"


def credits(agent, model):
    """Whether a trailer's agent and an archived model id are the same model: both are read, and read as equal."""
    named = model_of_agent(agent)
    return named is not None and named == model_of_id(model)


def label(model):
    """What to call a model on a page: "Sonnet 5.5" for a Claude id, and the id itself for any other."""
    read = model_of_id(model)
    return model if read is None else f"{read[0].capitalize()} {read[1]}"


def _author_time(value):
    """An archived author time as a number to match commits by, or None for a missing one. A boolean is no time: it
    would equal the commit made at 1 second."""
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def meet(entries, commits):
    """Which history commit each archived commit hash is: {hash: commit index}, for one agent's `entries`
    ({date: record}) and the history's `commits` (dicts with an "index", a "hash" and an author time "at").

    A hash that is a history commit's hash meets that commit. A commit that was rewritten since (a rebase, an amend)
    has a hash the history no longer holds, but not another author time, so each remaining hash meets the one history
    commit made at its author time that no hash took, provided no other remaining hash was made at that time; with
    two claimants or two candidates it is not known which is which, and the hash meets nothing. A hash with no
    author time meets by its hash only, as does one whose entries (it may be under two days, for work that crossed
    midnight) disagree on it, and a commit without an author time is only ever met by its hash."""
    by_hash = {commit["hash"]: commit["index"] for commit in commits}
    times = {}
    for record in entries.values():
        for archived, tie in record.get("commits", {}).items():
            found = times.setdefault(archived, set())
            when = _author_time(tie.get("at"))
            if when is not None:
                found.add(when)
    met = {archived: by_hash[archived] for archived in sorted(times) if archived in by_hash}
    taken = set(met.values())
    remaining = [archived for archived in sorted(times) if archived not in met]
    claimed = Counter(when for archived in remaining for when in times[archived])
    free = {}
    for commit in commits:
        if commit["at"] is not None and commit["index"] not in taken:
            free.setdefault(commit["at"], []).append(commit["index"])
    for archived in remaining:
        if len(times[archived]) != 1:
            continue
        (when,) = times[archived]
        if claimed[when] == 1 and len(free.get(when, ())) == 1:
            met[archived] = free[when][0]
    return met


def _spread(date, rest, recipients):
    """The "m" shares of one day's rest (a mix) among the day's `recipients`, in order of commit index. Each cell goes,
    in proportion to the lines the commits changed, to the recipients whose agent credits its model, or to all of
    them when none does, so that a model or an agent the name readers cannot read is spread by lines."""
    mixes = {}
    for cell in sorted(rest):
        credited = [c for c in recipients if credits(c["agent"], cell[0])] or recipients
        lines = sum(c["churn"] for c in credited)
        for commit in credited:
            add(mixes.setdefault(commit["index"], {}), {cell: rest[cell]}, commit["churn"] / lines)
    return [Share(index, "m", date, mixes[index]) for index in sorted(mixes) if total(mixes[index]) > 0]


def measured(key, entries, commits):
    """The shares of the tokens an agent's usage was measured for, from the archive reader `key`: `entries` is the
    agent's {date: record} and `commits` the history's. In date order, and within a date the "t" shares before the
    "m" shares, each by commit index.

    A record's tie that `meet` finds a commit for is that commit's "t" share, whole and dated with the record's
    date, whatever kind of commit it is and whatever day it was made: a tie says what the commit took. What the
    record holds beyond its met ties (an unmet tie stays in it) is the day's rest, which is spread over the day's
    commits that this agent made (their `source` is `key`) and changed lines in (`churn` above 0), and goes
    nowhere on a day with none. No share of no tokens is made."""
    ordered = sorted(commits, key=lambda c: c["index"])
    met = meet(entries, ordered)
    by_day = {}
    for commit in ordered:
        if commit["source"] == key and commit["churn"] > 0:
            by_day.setdefault(commit["day"], []).append(commit)
    shares = []
    for date in sorted(entries):
        record = entries[date]
        ties = []
        tied = {}
        for archived in sorted(record.get("commits", {})):
            if archived in met:
                whole = {}
                add(whole, mix_of(record["commits"][archived]["models"]))
                add(tied, whole)
                ties.append(Share(met[archived], "t", date, whole))
        ties.sort(key=lambda share: share.index)
        shares.extend(share for share in ties if total(share.mix) > 0)
        recipients = by_day.get(date)
        if recipients:
            shares.extend(_spread(date, less(mix_of(record["models"]), tied), recipients))
    return shares


class Profiles:
    """What one archive reader's agents spent a line changed, as `profiles` measured it: `of(agent)` is a mix per line,
    or None for every agent when none of them changed lines on a measured day.

    `received` holds, for each agent with a commit that changed lines on a measured day (in order of its first such
    commit), the mix its commits were given there, and `lines` the lines they changed; `scale` is the factor that
    makes those rates give back all the reader measured, which they do only when no rate is blended with its
    parent's (`of`). `whole`, given when those commits were given nothing at all, is everything the reader
    measured: the pooled rate is then that over the lines they changed."""

    def __init__(self, received, lines, scale, whole=None):
        self._received = received
        self._lines = lines
        self._scale = scale
        self._whole = whole

    def of(self, agent):
        """The mix per line `agent` is estimated at, as a new mix. It is built from three levels, each a parent of the
        next. The pool is the pooled rate of every measured agent, as measured. An agent has its own level: the rate
        its own commits on measured days, under its exact name, were given. An agent of a Claude family has a
        family level: the pooled rate of the family's measured agents, with the tokens of the model each lending
        agent names put under the estimated agent's own model id, so that they are priced as that model; cells of a
        helper model keep their name. When the agent has an own level, its family level is made of the family's
        other agents only, so that its own tokens count once; when it has none, the family level pools every agent
        of the family, itself among them if it changed lines there.

        The family level is blended with the pool, and the own level with the family level where there is one,
        else with the pool (`_blend`), as if the parent had been measured over SMALL_SAMPLE_LINES more lines, or
        SMALL_SAMPLE_SHARE of every measured agent's lines when that is more: a level measured over few lines leans
        on its parent. The pool is not blended: it stays the reader's measured tokens over its agents' lines. A level
        that holds no tokens is skipped, and its parent is used as it is: an agent whose trailer names one model on
        days the archive holds only another was given nothing there, but its lines did not cost nothing. When no
        measured agent was given anything, no own or family level holds tokens, and every agent takes the pooled
        rate of the whole measured mix, under the model ids the archive recorded."""
        if self._scale is None:
            return None
        prior = max(SMALL_SAMPLE_LINES, SMALL_SAMPLE_SHARE * self._lines_of(list(self._received)))
        if self._whole is not None:
            rate = {}
            add(rate, self._whole, 1 / self._lines_of(list(self._received)))
        else:
            rate = self._per_line(list(self._received))
        own = self._holds([agent])
        read = model_of_agent(agent)
        if read is not None:
            family = [other for other in self._received if (model_of_agent(other) or (None,))[0] == read[0]
                      and not (own and other == agent)]
            if self._holds(family):
                rate = _blend(self._per_line(family, id_of_agent(agent)), self._lines_of(family), rate, prior)
        if own:
            rate = _blend(self._per_line([agent]), self._lines[agent], rate, prior)
        return rate

    def _holds(self, names):
        """Whether `names`, all of them measured, were given any tokens between them."""
        return all(name in self._received for name in names) and \
            sum(total(self._received[name]) for name in names) > 0

    def _lines_of(self, names):
        """The lines the commits of `names` changed on measured days."""
        return sum(self._lines[name] for name in names)

    def _per_line(self, names, relabel=None):
        """What `names` were given, over the lines they changed, times the scale. With `relabel`, an id, each name's
        cells for the model it credits are put under that id, at their own effort."""
        pool = {}
        for name in names:
            given = self._received[name]
            for cell in sorted(given):
                into = (relabel, cell[1]) if relabel is not None and credits(name, cell[0]) else cell
                add(pool, {into: given[cell]})
        rate = {}
        add(rate, pool, self._scale / self._lines_of(names))
        return rate


def _blend(rate, lines, parent, prior):
    """`rate`, measured over `lines`, blended with its `parent` rate as if that had been measured over `prior` lines
    more, as a new mix: each cell is (rate x lines + parent x prior) / (lines + prior). With no prior it is `rate`."""
    if not prior:
        return rate
    blended = {}
    add(blended, rate, lines / (lines + prior))
    add(blended, parent, prior / (lines + prior))
    return blended


def profiles(key, entries, commits, shares):
    """The rates of archive reader `key`'s agents, from `measured`'s `shares` for its `entries` ({date: record}) and
    the history's `commits`. A rate is built from the "t" and "m" shares of the commits `key`'s agents made on a
    measured day (a date of `entries`) and changed lines in, whatever day a share's tokens were spent on.

    Tokens that landed anywhere else (a merge, a commit with no trailer or another reader's, a commit of a day nobody
    measured or one without lines) and a day's tokens that landed nowhere were still spent on the work: planning and
    review are part of what the lines cost. So every rate is scaled by one factor, all of `key`'s measured tokens over
    the ones those commits were given. The pooled rate is then the measured tokens over the lines those commits
    changed, and the measured days' commits estimated at their agents' rates give back every measured token whenever
    every measured agent was given some; an agent given none borrows a rate (see `Profiles.of`), and then they give
    back more. That holds only when no rate is blended with its parent's (`Profiles.of`), and at the default
    SMALL_SAMPLE_LINES every own and family rate is. When those commits were given nothing at all (every token was
    tied to commits with no trailer, say), the pooled rate is everything `key` measured, summed over its days in
    date order, over the lines they changed: the reader's tokens per line. With no such commit there is no rate."""
    made = sorted((c for c in commits if c["source"] == key and c["churn"] > 0 and c["day"] in entries),
                  key=lambda c: c["index"])
    agent_of = {}
    received = {}
    lines = {}
    for commit in made:
        agent_of[commit["index"]] = commit["agent"]
        received.setdefault(commit["agent"], {})
        lines[commit["agent"]] = lines.get(commit["agent"], 0) + commit["churn"]
    for share in sorted(shares, key=lambda s: (s.index, s.day, s.kind)):
        if share.kind in ("t", "m") and share.index in agent_of:
            add(received[agent_of[share.index]], share.mix)
    landed = sum(total(mix) for mix in received.values())
    if landed > 0:
        spent = sum(total(mix_of(entries[date]["models"])) for date in sorted(entries))
        return Profiles(received, lines, spent / landed)
    if not made:
        return Profiles(received, lines, None)
    whole = {}
    for date in sorted(entries):
        add(whole, mix_of(entries[date]["models"]))
    return Profiles(received, lines, 1.0, whole)


def estimated(key, entries, commits, rates):
    """The "e" shares of the days archive reader `key` measured nothing on: each commit its agents made on a day that
    is not a date of `entries` and changed lines in is given its agent's rate (`rates.of`, `rates` being what
    `profiles` gives) times those lines, dated with its own day. A commit whose agent has no rate gets none. In order
    of day, then commit index."""
    shares = []
    for commit in sorted((c for c in commits if c["source"] == key and c["churn"] > 0 and c["day"] not in entries),
                         key=lambda c: (c["day"], c["index"])):
        rate = rates.of(commit["agent"])
        if rate is None:
            continue
        mix = {}
        add(mix, rate, commit["churn"])
        if total(mix) > 0:
            shares.append(Share(commit["index"], "e", commit["day"], mix))
    return shares


def attribute(key, entries, commits):
    """Every share of archive reader `key`'s tokens: what `measured` gives its `entries`, then the estimates of the
    days it measured nothing on."""
    shares = measured(key, entries, commits)
    return shares + estimated(key, entries, commits, profiles(key, entries, commits, shares))


def effort_shares(entries):
    """How one archive reader's tokens divide by effort, from its `entries` ({date: record}): a function from a model
    id and a counter (one of tokens.COUNTERS) to {effort: fraction}, the fractions of that counter's tokens recorded
    at each effort, summing to 1, or None when the entries recorded none of it at any effort. A bucket of no recorded
    effort is no part of a share.

    The tokens are the model's own, as its id was archived, on every day; else, when the model recorded none of the
    counter, those of every model of its family (all Opus models together), when `model_of_id` reads one; else those
    of every bucket of the entries. An effort with none of the counter is not in the result. The sums are made in
    order of date, model and effort, so they are the same whatever order the entries come in."""
    by_model, by_family, overall = {}, {}, {}
    for date in sorted(entries):
        models = entries[date]["models"]
        for model in sorted(models):
            read = model_of_id(model)
            for effort in sorted(models[model]):
                if effort == tokens.UNRECORDED:
                    continue
                bucket = models[model][effort]
                levels = [by_model.setdefault(model, {}), overall]
                if read is not None:
                    levels.append(by_family.setdefault(read[0], {}))
                for level in levels:
                    for counter in tokens.COUNTERS:
                        sums = level.setdefault(counter, {})
                        sums[effort] = sums.get(effort, 0) + bucket.get(counter, 0)

    def shares(model, counter):
        read = model_of_id(model)
        for level in (by_model.get(model, {}), by_family.get(read[0], {}) if read else {}, overall):
            sums = level.get(counter, {})
            whole = sum(sums[effort] for effort in sorted(sums))
            if whole > 0:
                return {effort: sums[effort] / whole for effort in sorted(sums) if sums[effort] > 0}
        return None
    return shares


def divide_effort(model, effort, counts, shares):
    """One cell's `counts` (all of KEYS) by the effort they are shown under, {effort: counts}, as new counts. A cell of
    a recorded effort stays whole under it. A cell of none is divided counter by counter at `shares(model, counter)`
    (effort_shares): each counter that holds tokens and has a share goes to the efforts it names, and the rest stays
    under tokens.UNRECORDED, which is left out when it holds no tokens. The lifetimes of cache writes (WRITES) are
    parts of `cache_write`, and follow its share, so that each part's lifetimes are within its own writes and a part
    costs its share of what the cell did. A cell of which nothing was divided is returned whole: its one key is its
    own effort."""
    if effort != tokens.UNRECORDED:
        return {effort: dict(counts)}
    kept = {k: 0 for k in KEYS}
    parts = {}
    for counter in tokens.COUNTERS:
        keys = (counter,) + (tokens.WRITES if counter == "cache_write" else ())
        found = shares(model, counter) if counts[counter] else None
        if found is None:
            for k in keys:
                kept[k] = counts[k]
            continue
        for other in sorted(found):
            part = parts.setdefault(other, {k: 0 for k in KEYS})
            for k in keys:
                part[k] += counts[k] * found[other]
    if not parts:
        return {effort: kept}
    if sum(kept[k] for k in tokens.COUNTERS) > 0:
        parts[tokens.UNRECORDED] = kept
    return parts
