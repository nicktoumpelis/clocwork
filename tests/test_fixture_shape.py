"""The dashboard suite tests the page against tests/dashboard/fixture.py, so
the fixture must carry every key the analyser writes; otherwise the suite
passes against a page shape the tool no longer produces."""

import importlib.util
import os
import unittest

from clocwork import analyse as an

_spec = importlib.util.spec_from_file_location(
    "dashboard_fixture", os.path.join(os.path.dirname(__file__), "dashboard", "fixture.py"))
fixture = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fixture)

ENTRY = {"turns": 1, "models": {"claude-opus-5": {"unrecorded": {
    "turns": 1, "input": 0, "output": 1, "cache_read": 0, "cache_write": 0}}}}


class TestFixtureShape(unittest.TestCase):
    def test_the_tokens_block_has_the_analysers_keys(self):
        want = set(an.token_summary({}, []))
        self.assertEqual(set(an.token_summary({"2026-01-01": {"claude-code": ENTRY}}, [])), want)
        for tokens, sources in ((True, False), (False, False), (True, True)):
            with self.subTest(tokens=tokens, sources=sources):
                self.assertEqual(set(fixture.build(tokens=tokens, sources=sources)["summary"]["tokens"]), want)

    def test_the_empty_tokens_block_is_what_the_analyser_writes_for_no_archive(self):
        self.assertEqual(fixture.NO_TOKENS, an.token_summary({}, []))

    def test_a_source_entry_has_the_analysers_keys(self):
        want = set(an.token_summary({"2026-01-01": {"claude-code": ENTRY}}, [])["sources"][0])
        self.assertEqual(set(fixture.build()["summary"]["tokens"]["sources"][0]), want)

    def test_a_by_model_row_has_the_analysers_keys(self):
        want = set(an.token_summary({"2026-01-01": {"claude-code": ENTRY}}, [])["by_model"][0])
        for sources in (False, True):
            with self.subTest(sources=sources):
                rows = fixture.build(sources=sources)["summary"]["tokens"]["by_model"]
                self.assertTrue(rows)
                for row in rows:
                    self.assertEqual(set(row), want)

    def test_the_by_model_rows_add_up_to_the_blocks_totals(self):
        # The page's Total row shows the block's totals and its checks compare them with these rows.
        for sources in (False, True):
            with self.subTest(sources=sources):
                block = fixture.build(sources=sources)["summary"]["tokens"]
                rows = block["by_model"]
                self.assertEqual(sum(r["tokens"] for r in rows), block["measured_total"])
                self.assertEqual(sum(r["estimated"] for r in rows), block["estimated_total"])


if __name__ == "__main__":
    unittest.main()
