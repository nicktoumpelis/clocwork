"""Model names and mixes, and which commit a measured day's archived tokens go to."""
import copy
import itertools
import time
import unittest
from unittest import mock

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
        # Lines a hand-built history could hold: added without compensation, as Python 3.11's sum() adds them,
        # 0.1 + 0.2 + 0.3 is not 0.3 + 0.2 + 0.1 to the last bit, and each commit's part of the day is its lines over
        # that sum, so the commits are summed in one order. (From 3.12 sum() compensates, and these agree.)
        entries = {DAY: rec([(SONNET, "high", 1.0)])}
        commits = [commit(i, "Claude Sonnet 5.5", lines) for i, lines in enumerate((0.1, 0.2, 0.3))]
        forward = at.measured("claude-code", entries, commits)
        self.assertEqual(as_table(forward), as_table(at.measured("claude-code", entries, commits[::-1])))
        self.assertAlmostEqual(got(forward, 2), 0.5)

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


EARLIER = "2026-11-10"


def estimates(shares):
    """Each estimated commit's mix, {index: {cell: input tokens to six places}}. Only input is ever recorded here."""
    return {s.index: {cell: round(held["input"], 6) for cell, held in s.mix.items()} for s in shares if s.kind == "e"}


def same_estimates_in_any_order(test):
    """Assert that `test`'s history, fractions and relabelled cases give the very same estimates whatever order the
    entries, the commits, the shares and their cells come in."""
    for label, (entries, commits) in (("history", test.history()), ("fractions", test.fractions()),
                                      ("relabelled", test.relabelled())):
        with test.subTest(label):
            shares = at.measured("claude-code", entries, commits)
            expected = as_table(at.estimated("claude-code", entries, commits,
                                             at.profiles("claude-code", entries, commits, shares)))
            test.assertTrue(expected)
            for e, c in itertools.product((entries, backwards(entries)), (commits, commits[::-1])):
                made = at.measured("claude-code", e, c)
                # The shares as made, in the opposite order, and each with its cells in the opposite order.
                for s in (made, made[::-1], [s._replace(mix=backwards(s.mix)) for s in made]):
                    p = at.profiles("claude-code", e, c, s)
                    test.assertEqual(as_table(at.estimated("claude-code", e, c, p)), expected)
                    test.assertEqual(as_table(at.estimated("claude-code", e, c[::-1], p)), expected)


# These tests pin the rate arithmetic without the small-sample blend; TestSmallSample runs it at its defaults.
@mock.patch.multiple(at, SMALL_SAMPLE_LINES=0, SMALL_SAMPLE_SHARE=0)
class TestEstimated(unittest.TestCase):
    def history(self):
        """Two measured days and one nobody measured. On the first, Sonnet 5.5 changed 100 lines and was given the
        1200 Sonnet tokens, Opus 5.5 changed 50 and was given the 900 Opus ones; the 300 of the second day landed on
        no commit. All 2400 measured over the 2100 that landed is a scale of 8/7."""
        entries = {DAY: rec([(SONNET, "high", 1200), (OPUS, "high", 900)]),
                   NEXT_DAY: rec([(SONNET, "high", 300)])}
        commits = [commit(0, "Claude Sonnet 5.5", 100), commit(1, "Claude Opus 5.5", 50),
                   commit(2, "Claude Sonnet 5.5", 70, day=EARLIER), commit(3, "Claude Opus 4.8", 35, day=EARLIER),
                   commit(4, "Claude Haiku 4.5", 21, day=EARLIER), commit(5, "Codex", 40, day=EARLIER, source="codex"),
                   commit(6, "Claude Sonnet 5.5", 0, day=EARLIER)]
        return entries, commits

    def estimated(self, entries, commits, key="claude-code"):
        return estimates(at.attribute(key, entries, commits))

    def test_an_agent_is_estimated_at_its_own_rate(self):
        # 1200 over 100 lines is 12 a line; 12 x 70 x 8/7.
        self.assertEqual(self.estimated(*self.history())[2], {(SONNET, "high"): 960})

    def test_an_unmeasured_model_borrows_its_familys_rate_under_its_own_name(self):
        # Opus 5.5's 900 over 50 lines is 18 a line; 18 x 35 x 8/7, relabelled from claude-opus-5-5.
        self.assertEqual(self.estimated(*self.history())[3], {("claude-opus-4-8", "high"): 720})

    def test_a_family_never_measured_gets_the_agents_pooled_mix(self):
        # 2100 over 150 lines is 14 a line, 8 of Sonnet and 6 of Opus; x 21 x 8/7, under the names they were
        # measured by.
        self.assertEqual(self.estimated(*self.history())[4], {(SONNET, "high"): 192, (OPUS, "high"): 144})

    def test_other_agents_and_commits_without_lines_get_no_estimate(self):
        self.assertEqual(sorted(self.estimated(*self.history())), [2, 3, 4])

    def test_an_estimate_is_dated_with_its_commits_day_and_follows_the_measured_shares(self):
        shares = at.attribute("claude-code", *self.history())
        self.assertEqual([(s.index, s.kind, s.day) for s in shares],
                         [(0, "m", DAY), (1, "m", DAY), (2, "e", EARLIER), (3, "e", EARLIER), (4, "e", EARLIER)])

    def test_profiles_give_back_the_measured_total_on_the_measured_commits(self):
        entries, commits = self.history()
        p = at.profiles("claude-code", entries, commits, at.measured("claude-code", entries, commits))
        self.assertAlmostEqual(sum(at.total(p.of(c["agent"])) * c["churn"] for c in commits[:2]), 2400)

    def test_one_agent_alone_is_estimated_at_todays_single_rate(self):
        # Measured 1800 + 600 = 2400 over the 150 lines changed on measured days is 16 a line; 126 lines nobody
        # measured are 2016.
        entries = {DAY: rec([(SONNET, "high", 1800)]), NEXT_DAY: rec([(SONNET, "high", 600)])}
        commits = [commit(0, "Claude Sonnet 5.5", 100), commit(1, "Claude Sonnet 5.5", 50),
                   commit(2, "Claude Sonnet 5.5", 126, day=EARLIER)]
        shares = at.attribute("claude-code", entries, commits)
        self.assertAlmostEqual(sum(at.total(s.mix) for s in shares if s.kind == "e"), 2016)

    def test_no_own_commit_with_lines_on_a_measured_day_means_no_estimate(self):
        # The first: the measured day has no commit at all. The second: the agent's one commit there changed no lines,
        # and the day's tokens are all tied to a merge.
        cases = {
            "no commit": ({DAY: rec([(SONNET, "high", 500)])},
                          [commit(0, "Claude Sonnet 5.5", 10, day=EARLIER)]),
            "all tied to a merge, no lines": ({DAY: rec([(SONNET, "high", 500)], {HA: (T, [(SONNET, "high", 500)])})},
                                              [commit(0, None, 0, hash=HA, source=None),
                                               commit(1, "Claude Sonnet 5.5", 0),
                                               commit(2, "Claude Sonnet 5.5", 10, day=EARLIER)]),
        }
        for label, (entries, commits) in cases.items():
            with self.subTest(label):
                p = at.profiles("claude-code", entries, commits, at.measured("claude-code", entries, commits))
                self.assertIsNone(p.of("Claude Sonnet 5.5"))
                self.assertIsNone(p.of("Claude Opus 4.8"))
                self.assertEqual(at.estimated("claude-code", entries, commits, p), [])

    def test_with_nothing_landed_on_its_own_commits_every_agent_takes_the_whole_measured_mix_per_line(self):
        # All 900 Sonnet tokens of the measured day are tied to a commit with no trailer, so the agent's own commit
        # there, 30 lines, is given nothing. Every agent then takes the 900 over those 30 lines, 30 a line, under
        # the record's own model and effort: 300 for 10 lines, 600 for Opus 4.8's 20, which no family level covers.
        entries = {DAY: rec([(SONNET, "high", 900)], {HA: (T, [(SONNET, "high", 900)])})}
        commits = [commit(0, None, 40, hash=HA, source=None), commit(1, "Claude Sonnet 5.5", 30),
                   commit(2, "Claude Sonnet 5.5", 10, day=EARLIER), commit(3, "Claude Opus 4.8", 20, day=EARLIER)]
        shares = at.attribute("claude-code", entries, commits)
        self.assertEqual(estimates(shares), {2: {(SONNET, "high"): 300}, 3: {(SONNET, "high"): 600}})
        self.assertEqual(got(shares, 0, "t"), 900)
        self.assertEqual(got(shares, 1), 0)

    def test_the_whole_measured_mix_is_summed_over_every_measured_day(self):
        # Two measured days, every token tied to a merge; the own commit of the first changed 50 lines. 1,000 Sonnet
        # and 500 Opus over 50 lines is 20 and 10 a line.
        entries = {DAY: rec([(SONNET, "high", 1000)], {HA: (T, [(SONNET, "high", 1000)])}),
                   NEXT_DAY: rec([(OPUS, "low", 500)], {HA: (T, [(OPUS, "low", 500)])})}
        commits = [commit(0, None, 0, hash=HA, source=None), commit(1, "Claude Sonnet 5.5", 50),
                   commit(2, "Claude Sonnet 5.5", 5, day=EARLIER)]
        self.assertEqual(estimates(at.attribute("claude-code", entries, commits)),
                         {2: {(SONNET, "high"): 100, (OPUS, "low"): 50}})

    def test_a_relabelled_helper_keeps_its_own_name(self):
        # Opus 5.5 was also given the 150 Haiku tokens, which no commit credits: 18 and 3 a line. In Opus 4.8's borrowed
        # profile the Opus cells are claude-opus-4-8, at their own effort, and the Haiku cells are still Haiku's.
        entries = {DAY: rec([(OPUS, "high", 900), (HAIKU, "low", 150)])}
        commits = [commit(0, "Claude Opus 5.5", 50), commit(1, "Claude Opus 4.8", 10, day=EARLIER)]
        self.assertEqual(self.estimated(entries, commits)[1], {("claude-opus-4-8", "high"): 180, (HAIKU, "low"): 30})

    def test_an_agent_is_its_exact_name_and_a_context_alias_borrows_from_its_family(self):
        # Opus 5.5 is given its 900 over 50 lines, 18 a line, and Opus 4.8 its 300 over 50, 6 a line. The 1M Opus 5.5
        # has no measured commit of its own, so it pools the family, 1200 over 100 lines, every Opus cell under its id.
        entries = {DAY: rec([(OPUS, "high", 900), ("claude-opus-4-8", "high", 300)])}
        commits = [commit(0, "Claude Opus 5.5", 50), commit(1, "Claude Opus 4.8", 50),
                   commit(2, "Claude Opus 5.5 (1M)", 10, day=EARLIER), commit(3, "Claude Opus 5.5", 10, day=EARLIER)]
        found = self.estimated(entries, commits)
        self.assertEqual(found[2], {(OPUS, "high"): 120})
        self.assertEqual(found[3], {(OPUS, "high"): 180})

    def test_an_agent_that_names_no_model_gets_the_agents_pooled_mix(self):
        # No family to borrow from: the pool of every measured agent, 14 a line x 21 x 8/7, as in the history.
        entries, commits = self.history()
        found = self.estimated(entries, commits + [commit(7, "Claude (unknown version)", 21, day=EARLIER)])
        self.assertEqual(found[7], {(SONNET, "high"): 192, (OPUS, "high"): 144})

    def test_tokens_that_landed_elsewhere_count_in_the_scale_and_not_in_a_rate(self):
        # Of the day's 2400 Sonnet tokens, 300 each are tied to a merge, to a Sonnet commit made on a day nobody
        # measured, to a Codex commit and to an Opus commit that changed no lines; the 1200 left go to the one Sonnet
        # commit of the day, 12 a line, and the 600 Opus tokens to the Opus commit with lines. 3000 over the 1800
        # given to the commits that changed lines on the day is 5/3: 20 a line. The commit on the unmeasured day keeps
        # its tie and is estimated as well.
        ties = {HA: (T, [(SONNET, "high", 300)]), HB: (T + 1, [(SONNET, "high", 300)]),
                "c" * 40: (T + 2, [(SONNET, "high", 300)]), "d" * 40: (T + 3, [(SONNET, "high", 300)])}
        entries = {DAY: rec([(SONNET, "high", 2400), (OPUS, "high", 600)], ties)}
        commits = [commit(0, "Claude Sonnet 5.5", 100), commit(1, None, 0, hash=HA, source=None),
                   commit(2, "Claude Sonnet 5.5", 10, day=EARLIER, hash=HB),
                   commit(3, "Claude Sonnet 5.5", 20, day=EARLIER),
                   commit(4, "Codex", 40, hash="c" * 40, source="codex"),
                   commit(5, "Claude Opus 5.5", 0, hash="d" * 40), commit(6, "Claude Opus 5.5", 50)]
        shares = at.attribute("claude-code", entries, commits)
        self.assertEqual(estimates(shares), {2: {(SONNET, "high"): 200}, 3: {(SONNET, "high"): 400}})
        self.assertEqual(got(shares, 2, "t"), 300)

    def test_a_rate_is_built_from_the_tied_and_measured_shares_only(self):
        # An estimate handed in with the measured shares, on a measured day's commit, is no part of a rate:
        # 1200 over 100 lines, times 8/7, as in the history.
        entries, commits = self.history()
        shares = at.measured("claude-code", entries, commits)
        stray = at.Share(0, "e", DAY, at.mix_of({SONNET: {"high": counts(1000)}}))
        for given in (shares, [stray] + shares):
            with self.subTest(given=len(given)):
                p = at.profiles("claude-code", entries, commits, given)
                self.assertAlmostEqual(at.total(p.of("Claude Sonnet 5.5")) * 7, 96)

    def test_an_agent_measured_and_given_nothing_borrows_its_familys_rate(self):
        # Opus 4.8 changed 100 lines on the measured day, but every token there was Opus 5.5's and went to the Opus
        # 5.5 commit. A commit that changed lines did not cost nothing, so Opus 4.8 borrows the family's pool: 900 over
        # the 150 lines both changed, 6 a line, under its own id.
        entries = {DAY: rec([(OPUS, "high", 900)])}
        commits = [commit(0, "Claude Opus 4.8", 100), commit(1, "Claude Opus 5.5", 50),
                   commit(2, "Claude Opus 4.8", 10, day=EARLIER)]
        self.assertEqual(self.estimated(entries, commits), {2: {("claude-opus-4-8", "high"): 60}})

    def test_an_agent_whose_family_was_given_nothing_gets_the_agents_pooled_mix(self):
        # Every token was Sonnet's and went to the Sonnet commit; neither Opus agent was given any. Opus 4.8 takes the
        # pool of every measured agent, 1200 over 200 lines, 6 a line, as measured.
        entries = {DAY: rec([(SONNET, "high", 1200)])}
        commits = [commit(0, "Claude Opus 4.8", 100), commit(1, "Claude Opus 5.5", 50),
                   commit(2, "Claude Sonnet 5.5", 50), commit(3, "Claude Opus 4.8", 10, day=EARLIER)]
        self.assertEqual(self.estimated(entries, commits), {3: {(SONNET, "high"): 60}})

    def relabelled(self):
        """Fractions whose sums come out differently to the last bit in another order, when an agent borrows from
        its family: Opus 5.5 is given three spellings of its model at one effort (0.1, 0.2 and 0.3), which all become
        one cell under Opus 4.8's id, and two days of 0.2 and 0.1 landed nowhere."""
        spellings = [(OPUS, "high", 0.1), ("claude-opus-5-5[1m]", "high", 0.2),
                     ("us.anthropic.claude-opus-5-5-v1:0", "high", 0.3)]
        entries = {DAY: rec(spellings, {HA: (T, spellings)}), NEXT_DAY: rec([(OPUS, "high", 0.2)]),
                   "2026-11-22": rec([(OPUS, "high", 0.1)])}
        commits = [commit(0, "Claude Opus 5.5", 10, hash=HA, at=T), commit(1, "Claude Opus 4.8", 7, day=EARLIER)]
        return entries, commits

    def test_a_borrowed_rate_pools_every_spelling_of_the_lenders_model(self):
        # 0.9 measured over 10 lines is 0.09 a line, all of it under claude-opus-4-8.
        found = self.estimated(*self.relabelled())
        self.assertEqual(list(found), [1])
        self.assertEqual(list(found[1]), [("claude-opus-4-8", "high")])
        self.assertAlmostEqual(found[1][("claude-opus-4-8", "high")], 0.63)

    def fractions(self):
        """Fractions whose sums come out differently to the last bit in another order: three ties to one commit, the
        first of three cells (0.1, 0.2 and 0.3 at three efforts) and the others of 0.2 and 0.3 in the first of those
        cells, and 0.7 that landed nowhere. Two commits nobody measured, whose order by index is not their order by
        day."""
        three = [(SONNET, "high", 0.1), (SONNET, "low", 0.2), (SONNET, "xhigh", 0.3)]
        entries = {DAY: rec(three, {HA: (T, three)}),
                   NEXT_DAY: rec([(SONNET, "high", 0.2)], {HA: (T, [(SONNET, "high", 0.2)])}),
                   "2026-11-22": rec([(SONNET, "high", 0.3)], {HA: (T, [(SONNET, "high", 0.3)])}),
                   "2026-11-23": rec([(SONNET, "high", 0.7)])}
        commits = [commit(0, "Claude Sonnet 5.5", 10, hash=HA, at=T),
                   commit(1, "Claude Sonnet 5.5", 7, day="2026-11-12"), commit(2, "Claude Sonnet 5.5", 3, day=EARLIER)]
        return entries, commits

    def test_estimates_come_in_day_then_commit_order(self):
        entries, commits = self.fractions()
        shares = at.attribute("claude-code", entries, commits)
        self.assertEqual([(s.index, s.kind, s.day) for s in shares if s.kind == "e"],
                         [(2, "e", EARLIER), (1, "e", "2026-11-12")])
        # 1.8 measured over the 10 lines changed on measured days is 0.18 a line.
        self.assertAlmostEqual(got(shares, 1, "e"), 1.26)
        self.assertAlmostEqual(got(shares, 2, "e"), 0.54)

    def test_the_very_same_estimates_whatever_order_anything_comes_in(self):
        same_estimates_in_any_order(self)

    def test_estimating_leaves_its_arguments_alone(self):
        entries, commits = self.history()
        shares = at.measured("claude-code", entries, commits)
        before = copy.deepcopy((entries, commits, shares))
        p = at.profiles("claude-code", entries, commits, shares)
        at.estimated("claude-code", entries, commits, p)
        at.attribute("claude-code", entries, commits)
        self.assertEqual((entries, commits, shares), before)
        p.of("Claude Sonnet 5.5")[(SONNET, "high")]["input"] = 0
        self.assertEqual(estimates(at.estimated("claude-code", entries, commits, p))[2], {(SONNET, "high"): 960})


OPUS_4_6 = "claude-opus-4-6"


def estimated_total(shares):
    return sum(at.total(s.mix) for s in shares if s.kind == "e")


class TestSmallSample(unittest.TestCase):
    """The blend at its defaults: a name's or a family's rate is (its tokens + prior x its parent's rate) over (its
    lines + prior), where the prior is 1,000 lines, or a hundredth of the lines all the agent's measured commits
    changed when that is more."""

    history = TestEstimated.history
    fractions = TestEstimated.fractions
    relabelled = TestEstimated.relabelled

    def test_the_defaults(self):
        self.assertEqual((at.SMALL_SAMPLE_LINES, at.SMALL_SAMPLE_SHARE), (1000, 0.01))

    def probe(self):
        """On the measured day 1,000 Sonnet lines were given 10,000,000 tokens and one 2-line Claude Opus 4.6
        commit 3,000,000; 100 older Opus 4.6 commits changed 300 lines each, 30,000 in all."""
        entries = {DAY: rec([(SONNET, "high", 10_000_000), (OPUS_4_6, "high", 3_000_000)])}
        commits = [commit(0, "Claude Sonnet 5.5", 1000), commit(1, "Claude Opus 4.6", 2)]
        commits += [commit(2 + i, "Claude Opus 4.6", 300, day=EARLIER) for i in range(100)]
        return entries, commits

    def test_a_name_measured_over_two_lines_is_estimated_near_the_pool(self):
        # Every token landed, so the scale is 1, and the 1,002 measured lines make the prior 1,000 (more than 10.02).
        # The pool is 10,000,000/1,002 Sonnet and 3,000,000/1,002 Opus 4.6 a line, 12,974.05 in all. Opus 4.6 has no
        # other name in its family, so its own rate, 1,500,000 a line over 2 lines, is blended once, with the pool:
        # (3,000,000 + 1,000 x pool)/1,002, which is 3,000,000/1,002 + 3,000,000,000/1,002^2 = 5,982.05 Opus and
        # 10,000,000,000/1,002^2 = 9,960.12 Sonnet, 15,942.17 a line. The 30,000 lines are 478,265,027: the 2-line
        # commit's own rate would make them 45,000,000,000 and the pool 389,221,557.
        shares = at.attribute("claude-code", *self.probe())
        self.assertEqual(round(estimated_total(shares)), 478_265_027)
        by_cell = {}
        for s in shares:
            if s.kind == "e":
                at.add(by_cell, s.mix)
        self.assertEqual({cell: round(held["input"]) for cell, held in by_cell.items()},
                         {(OPUS_4_6, "high"): 179_461_436, (SONNET, "high"): 298_803_590})

    def test_a_name_measured_over_many_lines_keeps_nearly_its_own_rate(self):
        # Sonnet 5.5 changed 100,000 lines and was given 1,000,000, 10 a line; Opus 5.5 100,000 lines and
        # 3,000,000, 30 a line. A hundredth of the 200,000 lines is 2,000, more than 1,000, so that is the prior. The
        # pool is 5 Sonnet and 15 Opus a line. Opus 5.5 has no other name in its family, so its own rate is blended
        # with the pool: 30 x 100,000/102,000 + pool x 2,000/102,000 = 505/17 Opus and 5/51 Sonnet, 1,520/51 =
        # 29.804 a line, within 0.2 of its own 30. 10 lines are 5,050/17 Opus and 50/51 Sonnet.
        entries = {DAY: rec([(SONNET, "high", 1_000_000), (OPUS, "high", 3_000_000)])}
        commits = [commit(0, "Claude Sonnet 5.5", 100_000), commit(1, "Claude Opus 5.5", 100_000),
                   commit(2, "Claude Opus 5.5", 10, day=EARLIER)]
        found = estimates(at.attribute("claude-code", entries, commits))[2]
        self.assertEqual(found, {(OPUS, "high"): round(5_050 / 17, 6), (SONNET, "high"): round(50 / 51, 6)})
        self.assertLess(abs(sum(found.values()) / 10 - 30), 0.2)

    def untied(self, lines):
        """Claude Sonnet 5.5's 1,000 lines given 10,000 Sonnet tokens, 10 a line, and a Claude (unknown version)
        commit of `lines` lines tied to 30 a line; an older unknown-version commit of 10 lines. The name carries no
        model, so it has no family, and its parent is the pool."""
        entries = {DAY: rec([(SONNET, "high", 10_000 + 30 * lines)], {HA: (T, [(SONNET, "high", 30 * lines)])})}
        commits = [commit(0, "Claude Sonnet 5.5", 1000), commit(1, "Claude (unknown version)", lines, hash=HA),
                   commit(2, "Claude (unknown version)", 10, day=EARLIER)]
        return estimates(at.attribute("claude-code", entries, commits))[2]

    def test_a_name_that_carries_no_model_is_blended_with_the_pool(self):
        # 50 lines: the pool is 11,500/1,050 = 230/21 a line, and the own rate (30 x 50 + 1,000 x 230/21)/1,050 =
        # 52,300/4,410 a line: 10 lines are 118.594, between the pool's 109.524 and the own 300.
        self.assertEqual(self.untied(50), {(SONNET, "high"): round(52_300 / 441, 6)})

    def test_the_blend_has_no_step_at_any_line_count(self):
        # 999 lines: the pool is 39,970/1,999 a line, the own rate (29,970 + 1,000 x 39,970/1,999)/1,999 =
        # 99,880,030/3,996,001; 10 lines are 249.950. 1,001 lines: the pool is 40,030/2,001, the own rate
        # (30,030 + 1,000 x 40,030/2,001)/2,001 = 100,120,030/4,004,001; 10 lines are 250.050. Two lines more move the
        # estimate by a tenth of a token, where a rule that switched to the own rate at 1,000 lines would move it from
        # the pool's 200 to 300.
        below, above = self.untied(999)[(SONNET, "high")], self.untied(1001)[(SONNET, "high")]
        self.assertEqual((below, above), (round(998_800_300 / 3_996_001, 6), round(1_001_200_300 / 4_004_001, 6)))
        self.assertLess(above - below, 0.11)

    def test_an_own_rate_with_no_sibling_and_a_small_family_lean_on_the_pool(self):
        # The history: a scale of 8/7, 150 measured lines, so the prior is 1,000. The pool is 64/7 Sonnet and 48/7
        # Opus a line, 16 in all.
        # Sonnet 5.5 (own 96/7 a line over 100 lines, no other Sonnet name measured): its own rate is blended with
        # the pool, 96/7 x 100/1,100 + pool x 1,000/1,100 = 736/77 Sonnet and 480/77 Opus. 70 lines: 7,360/11 =
        # 669.091 and 4,800/11 = 436.364.
        # Opus 4.8 (never measured) borrows Opus 5.5's family, 144/7 a line over 50 lines under its own id, blended
        # 50/1,050 with the pool: 48/49 Opus 4.8, 1,280/147 Sonnet, 320/49 Opus 5.5. 35 lines: 240/7, 6,400/21 and
        # 1,600/7. Haiku 4.5 has no family measured and takes the pool, unblended: 21 x 16 = 192 + 144.
        found = estimates(at.attribute("claude-code", *self.history()))
        self.assertEqual(found[2], {(SONNET, "high"): round(7_360 / 11, 6), (OPUS, "high"): round(4_800 / 11, 6)})
        self.assertEqual(found[3], {("claude-opus-4-8", "high"): round(240 / 7, 6),
                                    (SONNET, "high"): round(6_400 / 21, 6), (OPUS, "high"): round(1_600 / 7, 6)})
        self.assertEqual(found[4], {(SONNET, "high"): 192, (OPUS, "high"): 144})

    def test_one_name_alone_is_estimated_at_the_single_rate_whatever_the_prior(self):
        # 2,400 measured over 150 lines is 16 a line. The name has no other name in its family and is the whole pool,
        # so its one blend mixes 16 with 16: 126 lines are 2,016 at the default prior, at none and at a very large
        # one.
        entries = {DAY: rec([(SONNET, "high", 1800)]), NEXT_DAY: rec([(SONNET, "high", 600)])}
        commits = [commit(0, "Claude Sonnet 5.5", 100), commit(1, "Claude Sonnet 5.5", 50),
                   commit(2, "Claude Sonnet 5.5", 126, day=EARLIER)]
        for prior in (at.SMALL_SAMPLE_LINES, 0, 10 ** 9):
            with self.subTest(prior=prior), mock.patch.object(at, "SMALL_SAMPLE_LINES", prior):
                self.assertAlmostEqual(estimated_total(at.attribute("claude-code", entries, commits)), 2016, places=6)

    def test_an_own_rate_is_blended_with_its_familys_other_names_only(self):
        # Sonnet 5.5 changed 1,000 lines and was given 10,000; Opus 5.5 100 lines and 3,000 of Opus 5.5, 30 a line;
        # Opus 4.8 50 lines and 500 of Opus 4.8, 10 a line. Every token landed (scale 1); 1,150 lines make the prior
        # 1,000. The pool is 10,000/1,150 Sonnet, 3,000/1,150 Opus 5.5 and 500/1,150 Opus 4.8 a line.
        # Opus 5.5's parent is the family without it: Opus 4.8's 10 a line under claude-opus-5-5, blended 50/1,050
        # with the pool: 10 x 50/1,050 + 3,000/1,150 x 1,000/1,050 Opus 5.5, 10,000/1,150 x 1,000/1,050 Sonnet,
        # 500/1,150 x 1,000/1,050 Opus 4.8. Its own rate is 30 x 100/1,100 + parent x 1,000/1,100. 10 lines:
        # 287,900/5,313 = 54.188 Opus 5.5, 400,000/5,313 = 75.287 Sonnet, 20,000/5,313 = 3.764 Opus 4.8, 133.239 in
        # all. A parent that pooled Opus 5.5's own commits too would give 147.740.
        entries = {DAY: rec([(SONNET, "high", 10_000), (OPUS, "high", 3_000), ("claude-opus-4-8", "high", 500)])}
        commits = [commit(0, "Claude Sonnet 5.5", 1000), commit(1, "Claude Opus 5.5", 100),
                   commit(2, "Claude Opus 4.8", 50), commit(3, "Claude Opus 5.5", 10, day=EARLIER)]
        self.assertEqual(estimates(at.attribute("claude-code", entries, commits)),
                         {3: {(OPUS, "high"): round(287_900 / 5_313, 6), (SONNET, "high"): round(400_000 / 5_313, 6),
                              ("claude-opus-4-8", "high"): round(20_000 / 5_313, 6)}})

    def test_a_name_whose_own_commits_were_given_nothing_is_not_blended_with_them(self):
        # Opus 4.8 changed 100 lines and was given nothing; Opus 5.5 50 lines and 900. The own level is skipped, and
        # the family pools both, 900 over 150 lines, 6 a line under Opus 4.8's id, blended 150/1,150 with the pool,
        # 6 a line of Opus 5.5: 10 lines are 180/23 of Opus 4.8 and 1,200/23 of Opus 5.5, 60 in all. Blending the
        # empty own level in as well would give 10 x 1,000 x 6/1,100 = 54.5.
        entries = {DAY: rec([(OPUS, "high", 900)])}
        commits = [commit(0, "Claude Opus 4.8", 100), commit(1, "Claude Opus 5.5", 50),
                   commit(2, "Claude Opus 4.8", 10, day=EARLIER)]
        self.assertEqual(estimates(at.attribute("claude-code", entries, commits)),
                         {2: {("claude-opus-4-8", "high"): round(180 / 23, 6), (OPUS, "high"): round(1_200 / 23, 6)}})

    def test_a_family_given_nothing_is_not_blended_with_the_pool(self):
        # Every token was Sonnet's and went to the Sonnet commit; neither Opus agent was given any. Opus 4.8 takes the
        # pool, 1,200 over 200 lines, 6 a line: 60. Blending the empty family in would give 10 x 1,000 x 6/1,150.
        entries = {DAY: rec([(SONNET, "high", 1200)])}
        commits = [commit(0, "Claude Opus 4.8", 100), commit(1, "Claude Opus 5.5", 50),
                   commit(2, "Claude Sonnet 5.5", 50), commit(3, "Claude Opus 4.8", 10, day=EARLIER)]
        self.assertEqual(estimates(at.attribute("claude-code", entries, commits)), {3: {(SONNET, "high"): 60}})

    def test_with_the_line_floor_off_a_negligible_hundredth_comes_near_the_unblended_figures(self):
        # With no floor the prior is a hundredth of the history's 150 lines, 1.5: Sonnet 5.5's 70 lines are
        # (96/7 x 100 + 16 x 1.5) x 70/101.5 = 97,680/101.5 = 962.365 where the unblended rate gives 960, and Opus
        # 4.8's 35 are 715.340 where it gives 720.
        with mock.patch.object(at, "SMALL_SAMPLE_LINES", 0):
            found = estimates(at.attribute("claude-code", *self.history()))
        self.assertAlmostEqual(sum(found[2].values()), 97_680 / 101.5, places=6)
        self.assertAlmostEqual(sum(found[3].values()), 715.339806, places=5)

    def test_the_very_same_estimates_whatever_order_anything_comes_in(self):
        same_estimates_in_any_order(self)


def bucketed(rows):
    """One agent's entries, {date: record}, made as the readers make them. `rows` is [(date, model, effort,
    {counter: tokens})], the counters not given being 0."""
    days = {}
    for date, model, effort, given in rows:
        tokens.record(days, date, model, {**tokens.empty_counts(), **given}, effort=effort)
    return days


def cell(**given):
    """A cell's counts: every key of KEYS, those not given 0."""
    return {k: given.get(k, 0) for k in at.KEYS}


def stub_shares(table):
    """A shares function that answers from `table`, {counter: {effort: fraction}}, for any model."""
    return lambda model, counter: table.get(counter)


def rounded(parts):
    return {effort: {k: round(v, 9) for k, v in counts.items()} for effort, counts in parts.items()}


class TestEffortShares(unittest.TestCase):
    def test_a_models_share_is_its_recorded_tokens_by_effort_counter_by_counter(self):
        # Input: 600 at high and 200 at xhigh; output: 100 and 300. The unrecorded bucket is no part of a share.
        shares = at.effort_shares(bucketed([(DAY, SONNET, "high", {"input": 600, "output": 100}),
                                            (DAY, SONNET, "xhigh", {"input": 200, "output": 300}),
                                            (NEXT_DAY, SONNET, None, {"input": 400, "output": 80})]))
        self.assertEqual(shares(SONNET, "input"), {"high": 0.75, "xhigh": 0.25})
        self.assertEqual(shares(SONNET, "output"), {"high": 0.25, "xhigh": 0.75})

    def test_the_share_sums_a_models_buckets_over_every_day(self):
        shares = at.effort_shares(bucketed([(DAY, SONNET, "high", {"input": 100}),
                                            (NEXT_DAY, SONNET, "high", {"input": 200}),
                                            (NEXT_DAY, SONNET, "low", {"input": 100})]))
        self.assertEqual(shares(SONNET, "input"), {"high": 0.75, "low": 0.25})

    def test_a_model_with_none_recorded_takes_its_familys_share(self):
        # Opus 5.5 recorded 10 at low and 30 at max; Opus 4.8 and Opus 4.1, which the entries do not hold, are Opus.
        shares = at.effort_shares(bucketed([(DAY, SONNET, "high", {"input": 600}),
                                            (DAY, SONNET, "xhigh", {"input": 200}),
                                            (DAY, OPUS, "low", {"input": 10}), (DAY, OPUS, "max", {"input": 30}),
                                            (DAY, "claude-opus-4-8", None, {"input": 100})]))
        for model in ("claude-opus-4-8", "claude-opus-4-1"):
            with self.subTest(model=model):
                self.assertEqual(shares(model, "input"), {"low": 0.25, "max": 0.75})

    def test_a_family_with_none_recorded_and_a_model_of_no_family_take_every_buckets_share(self):
        # 600 + 200 Sonnet and 200 gpt-5.4 recorded. gpt-5.5 has no family: gpt-5.4's share alone is not its share.
        shares = at.effort_shares(bucketed([(DAY, SONNET, "high", {"input": 600}),
                                            (DAY, SONNET, "xhigh", {"input": 200}),
                                            (DAY, "gpt-5.4", "low", {"input": 200}),
                                            (DAY, "gpt-5.5", None, {"input": 100}),
                                            (DAY, "claude-opus-4-8", None, {"input": 100})]))
        for model in ("claude-opus-4-8", "gpt-5.5"):
            with self.subTest(model=model):
                self.assertEqual(shares(model, "input"), {"high": 0.6, "xhigh": 0.2, "low": 0.2})

    def test_a_level_that_recorded_none_of_the_counter_is_passed_over(self):
        # Sonnet 5.5 recorded input at high only, and no output at any effort; Sonnet 4.6 recorded output at max.
        shares = at.effort_shares(bucketed([(DAY, SONNET, "high", {"input": 100}),
                                            (DAY, SONNET, "low", {"cache_read": 5}),
                                            (DAY, "claude-sonnet-4-6", "max", {"output": 50})]))
        self.assertEqual(shares(SONNET, "input"), {"high": 1.0})
        self.assertEqual(shares(SONNET, "output"), {"max": 1.0})

    def test_a_counter_no_effort_recorded_anywhere_has_no_share(self):
        shares = at.effort_shares(bucketed([(DAY, SONNET, "high", {"input": 100}),
                                            (DAY, OPUS, None, {"input": 50, "cache_write": 70})]))
        self.assertIsNone(shares(OPUS, "cache_write"))
        self.assertIsNone(shares("gpt-5.5", "output"))
        nothing = at.effort_shares(bucketed([(DAY, "gpt-5.5", None, {"input": 100, "output": 10})]))
        for counter in tokens.COUNTERS:
            with self.subTest(counter=counter):
                self.assertIsNone(nothing("gpt-5.5", counter))
        self.assertIsNone(at.effort_shares({})(SONNET, "input"))

    def test_the_very_same_shares_whatever_order_the_entries_come_in(self):
        # 0.1 + 0.2 + 0.3 is not 0.3 + 0.2 + 0.1 to the last bit.
        entries = bucketed([(DAY, SONNET, "high", {"input": 0.1}), (NEXT_DAY, SONNET, "high", {"input": 0.2}),
                            ("2026-11-22", SONNET, "high", {"input": 0.3}), (DAY, SONNET, "low", {"input": 0.3}),
                            (NEXT_DAY, SONNET, "low", {"input": 0.1}), ("2026-11-22", OPUS, "max", {"input": 0.2})])
        expected = {model: at.effort_shares(entries)(model, "input") for model in (SONNET, OPUS, "claude-opus-4-8")}
        self.assertEqual(set(expected[SONNET]), {"high", "low"})
        got_back = at.effort_shares(backwards(entries))
        self.assertEqual({model: got_back(model, "input") for model in expected}, expected)


class TestDivideEffort(unittest.TestCase):
    def test_a_recorded_effort_keeps_its_cell_whole(self):
        counts = cell(input=100, output=50)
        parts = at.divide_effort(SONNET, "high", counts, stub_shares({"input": {"low": 1.0}}))
        self.assertEqual(parts, {"high": counts})
        parts["high"]["input"] = 0
        self.assertEqual(counts["input"], 100)

    def test_an_unrecorded_cell_is_divided_counter_by_counter(self):
        parts = at.divide_effort(SONNET, "unrecorded", cell(input=400, output=80),
                                 stub_shares({"input": {"high": 0.75, "xhigh": 0.25},
                                              "output": {"high": 0.25, "xhigh": 0.75}}))
        self.assertEqual(rounded(parts), {"high": cell(input=300, output=20), "xhigh": cell(input=100, output=60)})

    def test_the_lifetimes_of_cache_writes_follow_the_cache_writes_share(self):
        # Input divides 3:1 and cache writes 2:3. Of the 1,000 writes 200 live five minutes, 400 an hour and 400
        # were not said; each effort's part holds the same fractions of each.
        parts = at.divide_effort(SONNET, "unrecorded", cell(input=100, cache_write=1000, write_5m=200, write_1h=400),
                                 stub_shares({"input": {"high": 0.75, "low": 0.25},
                                              "cache_write": {"high": 0.4, "low": 0.6}}))
        self.assertEqual(rounded(parts), {"high": cell(input=75, cache_write=400, write_5m=80, write_1h=160),
                                          "low": cell(input=25, cache_write=600, write_5m=120, write_1h=240)})

    def test_a_counter_with_no_share_stays_unrecorded(self):
        parts = at.divide_effort(SONNET, "unrecorded", cell(input=100, output=50, cache_write=30, write_5m=10),
                                 stub_shares({"input": {"high": 1.0}}))
        self.assertEqual(parts, {"high": cell(input=100), "unrecorded": cell(output=50, cache_write=30, write_5m=10)})

    def test_with_no_share_for_any_counter_the_cell_stays_whole(self):
        counts = cell(input=100, output=50)
        self.assertEqual(at.divide_effort("gpt-5.5", "unrecorded", counts, stub_shares({})), {"unrecorded": counts})

    def test_a_counter_of_nothing_is_not_divided(self):
        # Input has a share but holds nothing, so the cell is not divided at all.
        counts = cell(output=50)
        self.assertEqual(at.divide_effort(SONNET, "unrecorded", counts, stub_shares({"input": {"high": 1.0}})),
                         {"unrecorded": counts})

    def test_the_parts_are_asked_of_the_cells_own_model(self):
        asked = []
        at.divide_effort(OPUS, "unrecorded", cell(input=1),
                         lambda model, counter: asked.append((model, counter)) or {"high": 1.0})
        self.assertEqual(asked, [(OPUS, "input")])


if __name__ == "__main__":
    unittest.main()
