"""Model names and mixes, and which commit a measured day's archived tokens go to."""
import copy
import itertools
import time
import unittest

from clocwork import attribution as at
from clocwork import tokens

C = {"input": 1, "output": 2, "cache_read": 3, "cache_write": 4}

IDS = {
    "claude-opus-5-5": ("opus", "5.5"),
    "claude-opus-5": ("opus", "5"),
    "claude-fable-5-2": ("fable", "5.2"),
    "claude-haiku-4-5-20251001": ("haiku", "4.5"),
    "claude-opus-4-1-20250805": ("opus", "4.1"),
    "claude-sonnet-4-20250514": ("sonnet", "4"),
    "claude-opus-4.1": ("opus", "4.1"),
    "claude-opus-4-10": ("opus", "4.10"),
    "claude-sonnet-4-0": ("sonnet", "4"),
    "claude-opus-4-0": ("opus", "4"),
    "claude-opus-4-6[1m]": ("opus", "4.6"),
    "claude-sonnet-4-5@20250929": ("sonnet", "4.5"),
    "us.anthropic.claude-opus-4-1-20250805-v1:0": ("opus", "4.1"),
    "openrouter/anthropic/claude-sonnet-5.5": ("sonnet", "5.5"),
    "claude-3-5-sonnet-20241022": ("sonnet", "3.5"),
    "claude-3-opus-20240229": ("opus", "3"),
    "CLAUDE-OPUS-5-5": ("opus", "5.5"),
    "claude-3-opusx": None,
    "claude-opus-100-1": None,
    "gpt-5.5": None,
    "<synthetic>": None,
    "unknown": None,
    "": None,
    None: None,
    7: None,
}

AGENTS = {
    "Claude Opus 5.5": ("opus", "5.5"),
    "Claude Opus 5.5 (1M)": ("opus", "5.5"),
    "Claude Sonnet 4": ("sonnet", "4"),
    "Claude Sonnet 4.0": ("sonnet", "4"),
    "Claude Opus 4.10": ("opus", "4.10"),
    "Claude (unknown version)": None,
    "Codex": None,
    "Gemini": None,
    "": None,
    None: None,
}


class TestModelNames(unittest.TestCase):
    def test_an_id_names_its_family_and_version(self):
        for model, expected in IDS.items():
            with self.subTest(model=model):
                self.assertEqual(at.model_of_id(model), expected)

    def test_an_agent_names_its_family_and_version(self):
        for agent, expected in AGENTS.items():
            with self.subTest(agent=agent):
                self.assertEqual(at.model_of_agent(agent), expected)

    def test_an_agent_names_the_id_its_model_is_priced_by(self):
        self.assertEqual(at.id_of_agent("Claude Opus 4.7 (1M)"), "claude-opus-4-7")
        self.assertEqual(at.id_of_agent("Claude Sonnet 4"), "claude-sonnet-4")
        self.assertEqual(at.id_of_agent("Claude Sonnet 4.0"), "claude-sonnet-4")
        self.assertEqual(at.id_of_agent("Claude Opus 4.10"), "claude-opus-4-10")
        self.assertIsNone(at.id_of_agent("Codex"))

    def test_an_agent_credits_its_own_model_and_no_other(self):
        self.assertTrue(at.credits("Claude Opus 5.5 (1M)", "claude-opus-5-5"))
        self.assertTrue(at.credits("Claude Haiku 4.5", "claude-haiku-4-5-20251001"))
        self.assertTrue(at.credits("Claude Sonnet 4", "claude-sonnet-4-0"))
        self.assertTrue(at.credits("Claude Sonnet 4.0", "claude-sonnet-4"))
        for agent, model in (("Claude Opus 5.5", "claude-opus-5"), ("Claude Opus 5", "claude-opus-5-5"),
                             ("Claude Opus 4", "claude-opus-4-10"), ("Claude Opus 4.1", "claude-opus-4-10"),
                             ("Codex", "gpt-5.5"), ("Claude (unknown version)", "claude-opus-5"),
                             (None, "claude-opus-5")):
            with self.subTest(agent=agent, model=model):
                self.assertFalse(at.credits(agent, model))

    def test_an_agent_and_a_model_that_are_both_unread_do_not_credit_each_other(self):
        # Both read as None, which is not agreement.
        for agent, model in ((None, None), ("Codex", "unknown"), ("Claude (unknown version)", "<synthetic>")):
            with self.subTest(agent=agent, model=model):
                self.assertFalse(at.credits(agent, model))

    def test_labels(self):
        models = ("claude-sonnet-5-5", "claude-haiku-4-5-20251001", "gpt-5.5", "unknown")
        self.assertEqual([at.label(m) for m in models], ["Sonnet 5.5", "Haiku 4.5", "gpt-5.5", "unknown"])

    def test_a_long_name_is_read_in_time_linear_in_its_length(self):
        # Each case leaves nothing to find, shaped to make a backtracking pattern try every way of reading it. Linear,
        # each takes milliseconds; the bound leaves a wide margin.
        for label, model in (("claude- repeated", "claude-" * 20000),
                             ("a long run of digits", "claude-opus-" + "1" * 40000),
                             ("digits and hyphens", "claude-opus-1" + "-1" * 20000),
                             ("version first, repeated", "claude-1-" * 10000),
                             ("a long run of letters", "claude-" + "a" * 40000)):
            with self.subTest(label=label):
                start = time.perf_counter()
                at.model_of_id(model)
                self.assertLess(time.perf_counter() - start, 0.5)
        for label, agent in (("spaces", "Claude" + " " * 40000 + "x"),
                             ("digits", "Claude " + "1" * 40000),
                             ("Claude repeated", "Claude 1 " * 10000)):
            with self.subTest(label=label):
                start = time.perf_counter()
                at.model_of_agent(agent)
                self.assertLess(time.perf_counter() - start, 0.5)


class TestMixes(unittest.TestCase):
    def test_keys_are_the_four_counters_and_the_two_cache_write_parts(self):
        self.assertEqual(at.KEYS, tokens.COUNTERS + tokens.WRITES)

    def test_a_mix_carries_six_keys_and_totals_four(self):
        mix = at.mix_of({"m": {"high": {"turns": 3, "input": 1, "output": 2, "cache_read": 3, "cache_write": 4,
                                        "write_5m": 1}}})
        self.assertEqual(mix, {("m", "high"): {"input": 1, "output": 2, "cache_read": 3, "cache_write": 4,
                                               "write_5m": 1, "write_1h": 0}})
        self.assertEqual(at.total(mix), 10)

    def test_a_mix_has_a_cell_per_model_and_effort(self):
        mix = at.mix_of({"m": {"high": C, "low": C}, "n": {"high": C}})
        self.assertEqual(set(mix), {("m", "high"), ("m", "low"), ("n", "high")})
        self.assertEqual(at.total(mix), 30)

    def test_no_models_make_an_empty_mix(self):
        self.assertEqual(at.mix_of({}), {})
        self.assertEqual(at.total({}), 0)

    def test_add_scales_and_less_floors_at_nothing(self):
        a = at.mix_of({"m": {"high": C}})
        b = {}
        at.add(b, a, 0.5)
        at.add(b, a, 0.5)
        at.add(b, at.mix_of({"n": {"low": C}}))
        self.assertEqual(at.total(b), 20)
        other = at.mix_of({"m": {"high": {"input": 99, "output": 0, "cache_read": 0, "cache_write": 0}}, "x": {"y": C}})
        # m keeps 2 + 3 + 4 with its input floored at 0; n keeps its 10
        self.assertEqual(at.total(at.less(b, other)), 19)

    def test_add_leaves_the_mix_it_adds_alone(self):
        mix = at.mix_of({"m": {"high": C}})
        before = copy.deepcopy(mix)
        into = {}
        at.add(into, mix)
        at.add(into, mix)
        self.assertEqual(mix, before)
        self.assertEqual(at.total(into), 20)

    def test_less_gives_a_new_mix_of_the_cells_of_the_first(self):
        mix = at.mix_of({"m": {"high": C}, "n": {"low": C}})
        other = at.mix_of({"m": {"high": C}, "x": {"y": C}})
        mix_before, other_before = copy.deepcopy(mix), copy.deepcopy(other)
        rest = at.less(mix, other)
        self.assertEqual(set(rest), {("m", "high"), ("n", "low")})
        self.assertEqual(at.total(rest), 10)
        rest[("n", "low")]["input"] = 500
        self.assertEqual(mix, mix_before)
        self.assertEqual(other, other_before)


SONNET, OPUS, HAIKU = "claude-sonnet-5-5", "claude-opus-5-5", "claude-haiku-5-5"
HA, HB = "a" * 40, "b" * 40
DAY, NEXT_DAY = "2026-11-20", "2026-11-21"
T = 1_700_000_000


def counts(n):
    return {"input": n, "output": 0, "cache_read": 0, "cache_write": 0}


def rec(models, commits=None):
    """A record as the archive keeps it. `models` is [(model, effort, input tokens)]; `commits` is
    {hash: (author time, [(model, effort, input tokens)])}. A tie's tokens are in `models` as well, as in the archive,
    where the commits' entries are a part of the record's own totals."""
    days = {}
    for model, effort, n in models:
        tokens.record(days, DAY, model, counts(n), effort=effort)
    for commit_hash, (when, tied) in (commits or {}).items():
        for model, effort, n in tied:
            tokens.record_commit(days, DAY, commit_hash, when, model, counts(n), effort=effort)
    return days[DAY]


def commit(index, agent, churn, day=DAY, hash=None, at=None, source="claude-code"):
    return {"index": index, "hash": f"{index:040x}" if hash is None else hash, "at": at, "day": day,
            "agent": agent, "source": source, "churn": churn}


def got(shares, index, kind=None):
    """The tokens the shares of one commit (of one kind, when given) hold, to six places."""
    return round(sum(at.total(s.mix) for s in shares if s.index == index and kind in (None, s.kind)), 6)


def as_table(shares):
    return [(s.index, s.kind, s.day, {cell: tuple(held[k] for k in at.KEYS) for cell, held in s.mix.items()})
            for s in shares]


def backwards(value):
    """The same nested mappings with every one of them in the opposite order."""
    if isinstance(value, dict):
        return {k: backwards(v) for k, v in reversed(list(value.items()))}
    return value


def tied_at(ties, date=DAY):
    """A record of nothing but ties, {hash: author time}, which is all `meet` reads of it. A tie whose time is the
    string "none" is written without one."""
    return {date: {"turns": 1, "models": {}, "commits": {
        h: {"models": {}} if when == "none" else {"at": when, "models": {}} for h, when in ties.items()}}}


def made(index, hash=None, at=None):
    return commit(index, "Claude Sonnet 5.5", 10, hash=hash, at=at)


class TestMeet(unittest.TestCase):
    def test_a_hash_in_the_history_meets_its_commit(self):
        entries = tied_at({HA: T})
        self.assertEqual(at.meet(entries, [made(0, at=T), made(5, hash=HA, at=T + 60)]), {HA: 5})

    def test_a_rewritten_commit_is_met_by_its_author_time(self):
        entries = tied_at({HA: T})
        self.assertEqual(at.meet(entries, [made(0, hash=HB, at=T), made(1, at=T + 60)]), {HA: 0})

    def test_an_author_time_two_commits_share_meets_neither(self):
        entries = tied_at({HA: T})
        self.assertEqual(at.meet(entries, [made(0, hash=HB, at=T), made(1, at=T)]), {})

    def test_two_archived_hashes_at_one_time_meet_nothing_by_time(self):
        entries = tied_at({HA: T, HB: T})
        self.assertEqual(at.meet(entries, [made(0, hash="d" * 40, at=T)]), {})

    def test_a_hash_match_is_not_taken_again_by_time(self):
        entries = tied_at({HA: T, HB: T})
        self.assertEqual(at.meet(entries, [made(0, hash=HA, at=T)]), {HA: 0})

    def test_a_commit_a_hash_took_leaves_the_other_at_that_time_to_a_rewritten_one(self):
        entries = tied_at({HA: T, HB: T})
        self.assertEqual(at.meet(entries, [made(0, hash=HA, at=T), made(1, at=T)]), {HA: 0, HB: 1})

    def test_the_same_hash_under_two_dates_is_one_hash(self):
        # Work that crossed midnight is archived under both days: not two hashes at one time.
        entries = {**tied_at({HA: T}), **tied_at({HA: T}, NEXT_DAY)}
        self.assertEqual(at.meet(entries, [made(0, hash=HB, at=T)]), {HA: 0})

    def test_a_hash_whose_entries_disagree_on_its_author_time_meets_nothing_by_time(self):
        entries = {**tied_at({HA: T}), **tied_at({HA: T + 1}, NEXT_DAY)}
        self.assertEqual(at.meet(entries, [made(0, hash=HB, at=T), made(1, hash="c" * 40, at=T + 1)]), {})

    def test_an_entry_without_a_usable_author_time_meets_by_hash_only(self):
        # True equals 1, so a commit made at time 1 would be met by it if a boolean counted as a time.
        entries = tied_at({HA: "none", HB: str(T + 1), "c" * 40: True, "d" * 40: None, "e" * 40: T + 3})
        commits = [made(0, hash="f" * 40, at=T), made(1, hash="1" * 40, at=T + 1), made(2, hash="2" * 40, at=1),
                   made(3, hash="e" * 40, at=T + 3)]
        self.assertEqual(at.meet(entries, commits), {"e" * 40: 3})

    def test_a_commit_without_an_author_time_is_never_met_by_time(self):
        self.assertEqual(at.meet(tied_at({HA: None}), [made(0, hash=HB, at=None)]), {})

    def test_an_author_time_may_be_a_float(self):
        self.assertEqual(at.meet(tied_at({HA: float(T)}), [made(0, hash=HB, at=T)]), {HA: 0})


class TestMeasured(unittest.TestCase):
    def day_a(self):
        # record: sonnet/high input 1000, opus/xhigh input 600, haiku/unrecorded input 300; tied to HA: sonnet/high 400
        entries = {DAY: rec([(SONNET, "high", 1000), (OPUS, "xhigh", 600), (HAIKU, None, 300)],
                            {HA: (T, [(SONNET, "high", 400)])})}
        commits = [commit(0, "Claude Sonnet 5.5", 10, hash=HA), commit(1, "Claude Sonnet 5.5", 30),
                   commit(2, "Claude Opus 5.5 (1M)", 60)]
        return entries, commits

    def busy(self):
        """Two days, six commits: one met by hash on both days, one rewritten and met by author time (its archived hash
        sorts before the first one's, though its index does not), a Codex commit that is no part of this agent's days,
        and shares that divide into fractions."""
        entries = {
            DAY: rec([(SONNET, "high", 1000), (OPUS, "xhigh", 600), (HAIKU, None, 300)],
                     {HA: (T, [(SONNET, "high", 400)]), "1" * 40: (T + 5, [(OPUS, "xhigh", 100)])}),
            NEXT_DAY: rec([(SONNET, "high", 500), (OPUS, "high", 200)], {HA: (T, [(SONNET, "high", 50)])}),
        }
        commits = [
            commit(0, "Claude Sonnet 5.5", 7, hash=HA),
            commit(1, "Claude Sonnet 5.5", 11),
            commit(2, "Claude Opus 5.5 (1M)", 13),
            commit(3, "Claude Opus 5.5", 17, day=NEXT_DAY, hash="c" * 40, at=T + 5),
            commit(4, "Claude Sonnet 5.5", 19, day=NEXT_DAY),
            commit(5, "Codex", 23, source="codex"),
        ]
        return entries, commits

    def test_a_share_names_its_commit_its_kind_its_day_and_its_mix(self):
        self.assertEqual(at.Share._fields, ("index", "kind", "day", "mix"))

    def test_tied_tokens_land_whole_and_the_rest_follows_the_crediting_model(self):
        shares = at.measured("claude-code", *self.day_a())
        self.assertEqual(got(shares, 0, "t"), 400)
        self.assertEqual([got(shares, i, "m") for i in (0, 1, 2)], [150 + 30, 450 + 90, 600 + 180])
        self.assertEqual(got(shares, 0) + got(shares, 1) + got(shares, 2), 1900)            # the record's total
        opus = [s.mix for s in shares if s.index == 2][0]
        self.assertEqual(opus[(OPUS, "xhigh")]["input"], 600)
        self.assertEqual(opus[(HAIKU, "unrecorded")]["input"], 180)

    def test_the_same_shares_whatever_order_the_commits_come_in(self):
        entries, commits = self.day_a()
        self.assertEqual(as_table(at.measured("claude-code", entries, commits)),
                         as_table(at.measured("claude-code", entries, commits[::-1])))

    def test_shares_come_in_date_then_kind_then_commit_order(self):
        entries, commits = self.busy()
        shares = at.measured("claude-code", backwards(entries), commits[::-1])
        self.assertEqual([(s.day, s.kind, s.index) for s in shares],
                         [(DAY, "t", 0), (DAY, "t", 3), (DAY, "m", 0), (DAY, "m", 1), (DAY, "m", 2),
                          (NEXT_DAY, "t", 0), (NEXT_DAY, "m", 3), (NEXT_DAY, "m", 4)])
        # A day's shares hold the day's record and nothing else: 1000 + 600 + 300, and 500 + 200.
        for day, expected in ((DAY, 1900), (NEXT_DAY, 700)):
            with self.subTest(day=day):
                self.assertEqual(round(sum(at.total(s.mix) for s in shares if s.day == day), 6), expected)

    def test_the_very_same_shares_whatever_order_anything_comes_in(self):
        entries, commits = self.busy()
        expected = as_table(at.measured("claude-code", entries, commits))
        self.assertEqual(len(expected), 8)
        for ordered in itertools.permutations(commits):
            with self.subTest(order=[c["index"] for c in ordered]):
                self.assertEqual(as_table(at.measured("claude-code", entries, list(ordered))), expected)
        self.assertEqual(as_table(at.measured("claude-code", backwards(entries), commits)), expected)
        self.assertEqual(as_table(at.measured("claude-code", backwards(entries), commits[::-1])), expected)

    def test_ties_are_summed_in_one_order_whatever_order_the_record_holds_them(self):
        # Fractions a file edited by hand could hold: 0.1 + 0.2 + 0.3 is not 0.3 + 0.2 + 0.1 to the last bit, and the
        # rest is the record less that sum.
        ties = {HA: (T, [(SONNET, "high", 0.1)]), HB: (T + 1, [(SONNET, "high", 0.2)]),
                "c" * 40: (T + 2, [(SONNET, "high", 0.3)])}
        commits = [commit(0, None, 0, hash=HA, source=None), commit(1, None, 0, hash=HB, source=None),
                   commit(2, None, 0, hash="c" * 40, source=None), commit(3, "Claude Sonnet 5.5", 10)]
        forward = at.measured("claude-code", {DAY: rec([(SONNET, "high", 1.0)], ties)}, commits)
        backward = at.measured("claude-code", {DAY: rec([(SONNET, "high", 1.0)], dict(reversed(ties.items())))},
                               commits)
        self.assertEqual(as_table(forward), as_table(backward))
        self.assertAlmostEqual(got(forward, 3, "m"), 0.4)

    def test_a_tie_lands_on_a_commit_of_any_kind_on_any_day(self):
        # Each record has 150 more than its tie. A merge, a commit with no trailer and a commit made the day after
        # the tokens were spent are met by their ties, and none of them is among the days' own commits.
        entries = {"2026-11-20": rec([(SONNET, "high", 250)], {HA: (T, [(SONNET, "high", 100)])}),
                   "2026-11-21": rec([(SONNET, "high", 250)], {HB: (T + 1, [(SONNET, "high", 100)])}),
                   "2026-11-22": rec([(SONNET, "high", 250)], {"c" * 40: (T + 2, [(SONNET, "high", 100)])})}
        commits = [commit(0, None, 0, day="2026-11-20", hash=HA, source=None),
                   commit(1, None, 40, day="2026-11-21", hash=HB, source=None),
                   commit(2, "Claude Sonnet 5.5", 30, day="2026-11-23", hash="c" * 40)]
        shares = at.measured("claude-code", entries, commits)
        self.assertEqual([got(shares, i, "t") for i in (0, 1, 2)], [100, 100, 100])
        self.assertEqual([s.kind for s in shares], ["t", "t", "t"])                         # the rest went nowhere
        self.assertEqual([s.day for s in shares], ["2026-11-20", "2026-11-21", "2026-11-22"])

    def test_the_rest_of_a_day_without_lines_changed_goes_nowhere(self):
        entries = {DAY: rec([(SONNET, "high", 500)])}
        commits = [commit(0, "Claude Sonnet 5.5", 0)]
        self.assertEqual(at.measured("claude-code", entries, commits), [])

    def test_a_commit_without_lines_changed_gets_none_of_the_rest(self):
        entries = {DAY: rec([(SONNET, "high", 500)])}
        commits = [commit(0, "Claude Sonnet 5.5", 0), commit(1, "Claude Sonnet 5.5", 10)]
        shares = at.measured("claude-code", entries, commits)
        self.assertEqual([(s.index, s.kind) for s in shares], [(1, "m")])
        self.assertEqual(got(shares, 1), 500)

    def test_a_day_with_no_commit_of_the_agent_gives_its_rest_to_nobody(self):
        entries = {DAY: rec([(SONNET, "high", 500)])}
        self.assertEqual(at.measured("claude-code", entries, []), [])

    def test_ties_larger_than_the_record_leave_no_negative_rest(self):
        entries = {DAY: rec([(SONNET, "high", 100)], {HA: (T, [(SONNET, "high", 150)])})}
        commits = [commit(0, "Claude Sonnet 5.5", 10, hash=HA), commit(1, "Claude Sonnet 5.5", 5)]
        shares = at.measured("claude-code", entries, commits)
        self.assertEqual(got(shares, 0, "t"), 150)
        self.assertTrue(all(v >= 0 for s in shares for cell in s.mix.values() for v in cell.values()))
        self.assertEqual(got(shares, 1, "m"), 0)
        self.assertEqual([(s.index, s.kind) for s in shares], [(0, "t")])

    def test_a_commit_whose_days_tokens_were_all_tied_elsewhere_gets_no_share(self):
        # The record's 400 are tied, whole, to a commit of the day before.
        entries = {DAY: rec([(SONNET, "high", 400)], {HA: (T, [(SONNET, "high", 400)])})}
        commits = [commit(0, "Claude Sonnet 5.5", 10, day="2026-11-19", hash=HA), commit(1, "Claude Sonnet 5.5", 30)]
        shares = at.measured("claude-code", entries, commits)
        self.assertEqual([(s.index, s.kind, s.day) for s in shares], [(0, "t", DAY)])

    def test_a_tie_of_no_tokens_makes_no_share(self):
        entries = {DAY: rec([(SONNET, "high", 300)], {HA: (T, [(SONNET, "high", 0)])})}
        commits = [commit(0, "Claude Sonnet 5.5", 10, hash=HA)]
        shares = at.measured("claude-code", entries, commits)
        self.assertEqual([(s.index, s.kind) for s in shares], [(0, "m")])
        self.assertEqual(got(shares, 0), 300)

    def test_a_tie_that_meets_no_commit_stays_in_the_rest(self):
        entries = {DAY: rec([(SONNET, "high", 500)], {HB: (T, [(SONNET, "high", 200)])})}
        commits = [commit(0, "Claude Sonnet 5.5", 10, hash=HA, at=T + 99)]
        shares = at.measured("claude-code", entries, commits)
        self.assertEqual([(s.index, s.kind) for s in shares], [(0, "m")])
        self.assertEqual(got(shares, 0), 500)

    def test_the_same_hash_under_two_dates_gets_a_tie_for_each(self):
        entries = {DAY: rec([(SONNET, "high", 500)], {HA: (T, [(SONNET, "high", 100)])}),
                   NEXT_DAY: rec([(SONNET, "high", 300)], {HA: (T, [(SONNET, "high", 40)])})}
        commits = [commit(0, "Claude Sonnet 5.5", 10, hash=HA)]
        shares = at.measured("claude-code", entries, commits)
        self.assertEqual([(s.day, s.kind, s.index, got([s], 0)) for s in shares],
                         [(DAY, "t", 0, 100), (DAY, "m", 0, 400), (NEXT_DAY, "t", 0, 40)])

    def test_another_agents_commits_get_nothing(self):
        entries = {DAY: rec([(SONNET, "high", 500)])}
        commits = [commit(0, "Claude Sonnet 5.5", 10), commit(1, "Codex", 40, source="codex"),
                   commit(2, None, 99, source=None)]
        shares = at.measured("claude-code", entries, commits)
        self.assertEqual([(s.index, s.kind) for s in shares], [(0, "m")])
        self.assertEqual(got(shares, 0), 500)

    def test_commits_of_another_day_get_none_of_a_days_rest(self):
        entries = {DAY: rec([(SONNET, "high", 500)])}
        commits = [commit(0, "Claude Sonnet 5.5", 10), commit(1, "Claude Sonnet 5.5", 90, day=NEXT_DAY)]
        shares = at.measured("claude-code", entries, commits)
        self.assertEqual([(s.index, s.kind) for s in shares], [(0, "m")])
        self.assertEqual(got(shares, 0), 500)

    def test_an_agent_that_names_no_model_spreads_by_lines(self):
        entries = {DAY: rec([("gpt-5.5", "high", 900)])}
        commits = [commit(0, "Codex", 20, source="codex"), commit(1, "Codex", 40, source="codex")]
        shares = at.measured("codex", entries, commits)
        self.assertEqual([got(shares, 0), got(shares, 1)], [300, 600])

    def test_a_claude_whose_trailer_names_no_version_credits_no_model(self):
        # "unknown" is a model no agent credits, so those 800 spread over all three commits; the Opus 400 go to the
        # two commits that name Opus 5.5, and the commit that names no version is no Opus commit.
        entries = {DAY: rec([(OPUS, "xhigh", 400), ("unknown", None, 800)])}
        commits = [commit(0, "Claude (unknown version)", 10), commit(1, "Claude Opus 5.5", 30),
                   commit(2, "Claude Opus 5.5", 10)]
        shares = at.measured("claude-code", entries, commits)
        self.assertEqual([got(shares, i) for i in (0, 1, 2)], [160, 300 + 480, 100 + 160])

    def test_a_model_no_commit_credits_goes_to_all_of_the_days_commits_by_lines(self):
        entries = {DAY: rec([(HAIKU, "low", 600)])}
        commits = [commit(0, "Claude Sonnet 5.5", 10), commit(1, "Claude Opus 5.5", 20)]
        shares = at.measured("claude-code", entries, commits)
        self.assertEqual([got(shares, 0), got(shares, 1)], [200, 400])

    def test_a_model_is_credited_across_a_provider_spelling_of_its_id(self):
        entries = {DAY: rec([("us.anthropic.claude-opus-5-5-v1:0", "high", 600)])}
        commits = [commit(0, "Claude Sonnet 5.5", 10), commit(1, "Claude Opus 5.5 (1M)", 20)]
        shares = at.measured("claude-code", entries, commits)
        self.assertEqual([got(shares, 0), got(shares, 1)], [0, 600])

    def test_measuring_leaves_its_arguments_alone(self):
        entries, commits = self.busy()
        entries_before, commits_before = copy.deepcopy(entries), copy.deepcopy(commits)
        at.measured("claude-code", entries, commits)
        self.assertEqual(entries, entries_before)
        self.assertEqual(commits, commits_before)


if __name__ == "__main__":
    unittest.main()
