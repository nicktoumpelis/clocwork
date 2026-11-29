"""Which commit gets which archived tokens: the vocabulary of that decision.

The archive (see tokens.py) keeps what a day's sessions used as a table of counts per model and effort, and the
tokens tied to a commit the same way. This module names the two things the rest of the attribution is written in.

A mix is that table: `{(model, effort): {key: count}}`, where every cell holds all of KEYS (the four counters and the
two parts of `cache_write` that a bucket may carry), so that sums and differences need no case for a missing key. A
share is a mix scaled by a factor: the part of a record's mix that one commit is given, made with `add`.

A model is named by its id in the archive ("claude-opus-4-1-20250805") and by an agent's name in a commit's trailer
("Claude Opus 4.1"); the two are the same model when they give the same family and version.

Everything here is a pure function of its arguments. Nothing reads or writes the archive, and nothing changes an
argument: a function that takes a mix gives its result as a new one, except `add`, which adds into the mix it is
given for the purpose.
"""

import re

from clocwork import agents, tokens

KEYS = tokens.COUNTERS + tokens.WRITES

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
    adding them would count them twice."""
    return sum(counts[k] for counts in mix.values() for k in tokens.COUNTERS)


def model_of_id(model):
    """The (family, version) of a Claude model id, such as ("opus", "5.5") for "claude-opus-5-5", or None for any
    other id. The id may be a provider's spelling of Anthropic's: a date, a Bedrock prefix, a dotted version and a
    context alias around it are all ignored, and the families may come before the version ("claude-opus-4-1") or
    after it ("claude-3-5-sonnet")."""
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
    return family, major if minor is None else f"{major}.{minor}"


def model_of_agent(agent):
    """The (family, version) of the Claude model a trailer's agent name gives ("Claude Opus 5.5 (1M)"), or None for
    any other agent and for a Claude whose model the trailer does not say. It reads a name as agents.py spells it, so
    the two agree on what a Claude name is."""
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
    return family.lower(), version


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
