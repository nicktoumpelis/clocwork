"""Model names and mixes: the vocabulary that attributing archived tokens to commits is written in."""
import copy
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
    "claude-opus-4-6[1m]": ("opus", "4.6"),
    "claude-sonnet-4-5@20250929": ("sonnet", "4.5"),
    "us.anthropic.claude-opus-4-1-20250805-v1:0": ("opus", "4.1"),
    "openrouter/anthropic/claude-sonnet-5.5": ("sonnet", "5.5"),
    "claude-3-5-sonnet-20241022": ("sonnet", "3.5"),
    "claude-3-opus-20240229": ("opus", "3"),
    "CLAUDE-OPUS-5-5": ("opus", "5.5"),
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
        self.assertIsNone(at.id_of_agent("Codex"))

    def test_an_agent_credits_its_own_model_and_no_other(self):
        self.assertTrue(at.credits("Claude Opus 5.5 (1M)", "claude-opus-5-5"))
        self.assertTrue(at.credits("Claude Haiku 4.5", "claude-haiku-4-5-20251001"))
        for agent, model in (("Claude Opus 5.5", "claude-opus-5"), ("Claude Opus 5", "claude-opus-5-5"),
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


if __name__ == "__main__":
    unittest.main()
