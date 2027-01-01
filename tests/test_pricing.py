import json
import tempfile
import unittest
from pathlib import Path

from coding_wand.codex_runner import note_codex_usage
from coding_wand.pricing import Price, Pricing, add_counts, anthropic_turn, codex_turn, load_pricing, merge_usage


class PricingTests(unittest.TestCase):
    def test_the_shipped_example_loads_and_matches_the_ids_the_clis_report(self) -> None:
        from coding_wand.pricing import load_pricing
        table = load_pricing(Path(__file__).resolve().parents[1] / "deploy" / "prices.example.json")
        assert table is not None
        self.assertEqual(table.currency, "$")
        self.assertEqual(table.price_for("claude-opus-5-5[1m]"), table.models["claude-opus-5-5"])
        self.assertEqual(table.price_for("claude-opus-5"), table.models["claude-opus-5"])
        self.assertEqual(table.price_for("gemini-4-carbon-medium"), table.models["gemini-4-carbon"])
        self.assertEqual(table.price_for("gpt-6.1-sol"), table.models["gpt-6.1-sol"])
        self.assertEqual(table.price_for("some-gateway-model"), table.models["default"])
        self.assertAlmostEqual(table.cost("claude-opus-5-5", input_tokens=1_000_000, cache_write_1h=1_000_000), 12)

    def setUp(self) -> None:
        self.pricing = Pricing(
            models={
                "claude-sonnet-5-5": Price(input=3, output=15, cache_read=0.3, cache_write=3.75, cache_write_1h=6),
                "claude-": Price(input=10, output=50, cache_read=1, cache_write=12.5),
                "default": Price(input=1, output=2),
            },
            currency="¥",
        )

    def test_match_exact_then_longest_prefix_then_default(self) -> None:
        self.assertEqual(self.pricing.price_for("claude-sonnet-5-5").input, 3)
        self.assertEqual(self.pricing.price_for("claude-opus-5-5").input, 10)
        self.assertEqual(self.pricing.price_for("gpt-5.5-codex").input, 1)
        self.assertEqual(self.pricing.price_for(None).input, 1)
        self.assertIsNone(Pricing(models={}).price_for("anything"))

    def test_cost_uses_the_cache_tier_prices(self) -> None:
        cost = self.pricing.cost(
            "claude-sonnet-5-5", input_tokens=1_000_000, cache_read=1_000_000, cache_write=1_000_000, output_tokens=1_000_000
        )
        self.assertAlmostEqual(cost, 3 + 0.3 + 3.75 + 15)
        one_hour = self.pricing.cost("claude-sonnet-5-5", cache_write_1h=1_000_000)
        self.assertAlmostEqual(one_hour, 6)
        self.assertAlmostEqual(self.pricing.cost("claude-opus-5-5", cache_write_1h=1_000_000), 12.5)
        self.assertIsNone(Pricing(models={}).cost("x", input_tokens=5))

    def test_load_file(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "prices.json"
            self.assertIsNone(load_pricing(path))
            path.write_text(json.dumps({"currency": "$", "models": {"gpt-5.5-codex": {"input": 1.25, "output": 10, "cache_read": 0.125, "cache_write": 0}}}), encoding="utf-8-sig")
            pricing = load_pricing(path)
            assert pricing is not None
            self.assertEqual(pricing.currency, "$")
            self.assertAlmostEqual(pricing.cost("gpt-5.5-codex", input_tokens=2_000_000), 2.5)
            path.write_text('{"models": {"m": {"input": -1, "output": 1}}}', encoding="utf-8")
            with self.assertRaises(ValueError):
                load_pricing(path)
            path.write_text("not json", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_pricing(path)
            path.write_text('{"models": {"m": {"output": 1}}}', encoding="utf-8")
            with self.assertRaises(ValueError):
                load_pricing(path)
            for bad in ('{"models": {}}', '{"models": {"m": 3}}', '{"models": {"m": {"input": 1, "output": 1, "cache_read": 0, "cache_write": 0, "cache_raed": 1}}}',
                        '{"models": {"m": {"input": NaN, "output": 1, "cache_read": 0, "cache_write": 0}}}'):
                path.write_text(bad, encoding="utf-8")
                with self.assertRaises(ValueError):
                    load_pricing(path)

    def test_anthropic_turn_counts(self) -> None:
        usage = {"input_tokens": 2, "cache_read_input_tokens": 295080, "cache_creation_input_tokens": 2682, "output_tokens": 3, "junk": "x"}
        self.assertEqual(anthropic_turn(usage), {"input_tokens": 2, "cache_read": 295080, "cache_write": 2682, "cache_write_1h": 0, "output_tokens": 3})
        self.assertEqual(anthropic_turn({"input_tokens": -5, "output_tokens": True}), {"input_tokens": 0, "cache_read": 0, "cache_write": 0, "cache_write_1h": 0, "output_tokens": 0})
        split = {"cache_creation_input_tokens": 300, "cache_creation": {"ephemeral_5m_input_tokens": 100, "ephemeral_1h_input_tokens": 200}}
        self.assertEqual(anthropic_turn(split)["cache_write"], 100)
        self.assertEqual(anthropic_turn(split)["cache_write_1h"], 200)
        price = Pricing(models={"m": Price(input=0, output=0, cache_read=0, cache_write=10, cache_write_1h=20)})
        self.assertAlmostEqual(price.cost("m", **anthropic_turn(split)), (100 * 10 + 200 * 20) / 1_000_000)
        unsplit = {"cache_creation_input_tokens": 1_000_000}
        self.assertAlmostEqual(price.cost("m", **anthropic_turn(unsplit, "1h")), 20)
        self.assertAlmostEqual(price.cost("m", **anthropic_turn(unsplit, "5m")), 10)
        self.assertAlmostEqual(price.cost("m", **anthropic_turn(split, "1h")), (100 * 10 + 200 * 20) / 1_000_000)

    def test_several_result_events_are_summed(self) -> None:
        first = {"input_tokens": 1, "cache_read_input_tokens": 10, "cache_creation_input_tokens": 5, "output_tokens": 2,
                 "cache_creation": {"ephemeral_1h_input_tokens": 5}}
        second = {"input_tokens": 3, "cache_read_input_tokens": 20, "cache_creation_input_tokens": 0, "output_tokens": 4}
        total = merge_usage(merge_usage(None, first), second)
        self.assertEqual(anthropic_turn(total), {"input_tokens": 4, "cache_read": 30, "cache_write": 0, "cache_write_1h": 5, "output_tokens": 6})
        self.assertEqual(add_counts({"a": 1}, {"a": 2, "b": 3}), {"a": 3, "b": 3})

    def test_codex_usage_notes_replays_and_sub_threads(self) -> None:
        threads: dict = {}
        note_codex_usage(threads, {"threadId": "t", "turnId": "old", "tokenUsage": {"total": {"inputTokens": 700, "cachedInputTokens": 550, "outputTokens": 30}, "last": {"inputTokens": 300, "cachedInputTokens": 250, "outputTokens": 20}}}, "t", "cur")
        note_codex_usage(threads, {"threadId": "t", "turnId": "cur", "tokenUsage": {"total": {"inputTokens": 1600, "cachedInputTokens": 1300, "outputTokens": 120}, "last": {"inputTokens": 900, "cachedInputTokens": 750, "outputTokens": 90}}}, "t", "cur")
        note_codex_usage(threads, {"threadId": "child", "turnId": "c1", "tokenUsage": {"total": {"inputTokens": 90, "cachedInputTokens": 0, "outputTokens": 9}, "last": {"inputTokens": 90, "cachedInputTokens": 0, "outputTokens": 9}}}, "t", "cur")
        counts = None
        for first_total, first_last, last_total in threads.values():
            counts = add_counts(counts, codex_turn(first_total, first_last, last_total))
        self.assertEqual(counts, {"input_tokens": 150 + 90, "cache_read": 750, "cache_write": 0, "output_tokens": 90 + 9})

    def test_codex_turn_is_the_rise_over_the_thread_total_before_it(self) -> None:
        first_total = {"inputTokens": 1000, "cachedInputTokens": 800, "outputTokens": 50}
        first_last = {"inputTokens": 300, "cachedInputTokens": 250, "outputTokens": 20}
        final_total = {"inputTokens": 1600, "cachedInputTokens": 1300, "outputTokens": 120}
        self.assertEqual(
            codex_turn(first_total, first_last, final_total),
            {"input_tokens": 150, "cache_read": 750, "cache_write": 0, "output_tokens": 90},
        )


if __name__ == "__main__":
    unittest.main()
