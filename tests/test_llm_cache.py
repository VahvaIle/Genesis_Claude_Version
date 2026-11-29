"""LLM record/replay cache, per-run cost cap and the --allow-paid gate (no network)."""
import json
import types
import unittest

from genesis import db as dbmod
from genesis.llm import LLM, BudgetExceeded, LLMError, NotCached, ReplayLLM
from genesis.llm_cache import CostBudget, LLMCache, estimate_cost


class StubClient:
    """Mimics openai.OpenAI().chat.completions.create with a fixed answer and usage.cost."""

    def __init__(self, answer, cost=0.01):
        self.calls = 0
        outer = self

        def create(**kw):
            outer.calls += 1
            msg = types.SimpleNamespace(content=json.dumps(answer))
            usage = types.SimpleNamespace(prompt_tokens=100, completion_tokens=10, cost=cost)
            return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)], usage=usage)

        self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=create))


VALUES = dict(org="City of Helsinki", doc_type="decision", date="2026-09-09", body="Kaupunginvaltuusto",
              item_title="Uusi koulu", case_id="HEL 2026-000001", title="", text="Uusi koulu rakennetaan.")


class CacheTest(unittest.TestCase):
    def setUp(self):
        self.conn = dbmod.connect(":memory:")
        self.cache = LLMCache(":memory:")

    def test_second_identical_call_is_replayed_for_free(self):
        client = StubClient({"relevant": True})
        llm = LLM(self.conn, client=client, cache=self.cache, allow_paid=True)
        a = llm.call_json("filter", "filter", ref="chunk:1", **VALUES)
        b = llm.call_json("filter", "filter", ref="chunk:1", **VALUES)
        self.assertEqual(a, b)
        self.assertEqual(client.calls, 1)
        rows = self.conn.execute("SELECT cached, cost_usd, list_cost_usd FROM llm_calls ORDER BY id").fetchall()
        self.assertEqual([(r[0], r[1]) for r in rows], [(0, 0.01), (1, 0.0)])
        self.assertAlmostEqual(rows[1][2], 0.01)
        self.assertEqual(llm.cache_hits, 1)

    def test_different_input_is_not_replayed(self):
        client = StubClient({"relevant": True})
        llm = LLM(self.conn, client=client, cache=self.cache, allow_paid=True)
        llm.call_json("filter", "filter", **VALUES)
        llm.call_json("filter", "filter", **dict(VALUES, text="Toinen teksti kokonaan."))
        self.assertEqual(client.calls, 2)

    def test_replay_llm_never_calls_the_network(self):
        LLM(self.conn, client=StubClient({"relevant": False}), cache=self.cache, allow_paid=True) \
            .call_json("filter", "filter", **VALUES)
        replay = ReplayLLM(self.conn, self.cache)
        self.assertEqual(replay.call_json("filter", "filter", **VALUES), {"relevant": False})
        with self.assertRaises(NotCached):
            replay.call_json("filter", "filter", **dict(VALUES, text="Ei tallennettua vastausta."))

    def test_paid_calls_need_allow_paid(self):
        llm = LLM(self.conn, cache=self.cache, allow_paid=False)
        with self.assertRaises(LLMError) as ctx:
            llm.call_json("filter", "filter", **VALUES)
        self.assertTrue(ctx.exception.fatal)
        self.assertIn("--allow-paid", str(ctx.exception))

    def test_cost_cap_stops_before_the_call_that_would_pass_it(self):
        client = StubClient({"relevant": True}, cost=0.4)
        llm = LLM(self.conn, client=client, budget=CostBudget(1.0), allow_paid=True)
        llm.call_json("filter", "filter", **dict(VALUES, text="yksi " * 10))
        llm.call_json("filter", "filter", **dict(VALUES, text="kaksi " * 10))
        with self.assertRaises(BudgetExceeded):
            llm.call_json("filter", "filter", **dict(VALUES, text="kolme " * 10))
        self.assertEqual(client.calls, 2)
        self.assertAlmostEqual(llm.budget.spent, 0.8)
        self.assertTrue(llm.budget.exhausted)

    def test_cached_calls_do_not_use_the_budget(self):
        LLM(self.conn, client=StubClient({"relevant": True}, cost=0.9), cache=self.cache, allow_paid=True) \
            .call_json("filter", "filter", **VALUES)
        llm = LLM(self.conn, client=StubClient({}), cache=self.cache, budget=CostBudget(0.0), allow_paid=True)
        self.assertEqual(llm.call_json("filter", "filter", **VALUES), {"relevant": True})
        self.assertEqual(llm.budget.spent, 0.0)

    def test_estimate_grows_with_text_and_model_price(self):
        small = estimate_cost("openai/gpt-4.1-nano", "s", "x" * 300, 400)
        big = estimate_cost("openai/gpt-4.1", "s", "x" * 30000, 4000)
        self.assertLess(small, big)
        self.assertGreater(small, 0)


if __name__ == "__main__":
    unittest.main()
