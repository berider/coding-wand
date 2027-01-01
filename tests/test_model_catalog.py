from __future__ import annotations

import unittest

from coding_wand.model_catalog import (
    ModelInfo, agy_base, family_words, find, parse_agy_models, parse_codex_models, parse_official_models,
)

OFFICIAL = [
    {"id": "claude-opus-5", "display_name": "Claude Opus 5", "created_at": "2026-07-24T00:00:00Z",
     "max_input_tokens": 1000000,
     "capabilities": {"effort": {"supported": True, "low": {"supported": True}, "medium": {"supported": True},
                                 "high": {"supported": True}, "xhigh": {"supported": True}, "max": {"supported": True}}}},
    {"id": "claude-fable-5-1", "display_name": "Claude Fable 5.1", "created_at": "2026-08-28T00:00:00Z",
     "max_input_tokens": 1000000,
     "capabilities": {"effort": {"supported": True, "low": {"supported": True}, "medium": {"supported": True},
                                 "high": {"supported": True}, "xhigh": {"supported": True}, "max": {"supported": True}}}},
    {"id": "claude-haiku-4-5-20251001", "display_name": "Claude Haiku 4.5", "created_at": "2025-10-15T00:00:00Z",
     "max_input_tokens": 200000, "capabilities": {"effort": {"supported": False}}},
    {"id": "claude-fable-5", "display_name": "Claude Fable 5", "created_at": "2026-06-07T00:00:00Z",
     "max_input_tokens": 1000000, "capabilities": {"effort": {"supported": True, "high": {"supported": True}}}},
    "garbage", {"display_name": "no id"},
]


class OfficialCatalogueTests(unittest.TestCase):
    def test_official_models_become_entries_newest_first_with_1m_spelling(self) -> None:
        catalogue = parse_official_models(OFFICIAL)
        self.assertEqual([m.value for m in catalogue],
                         ["claude-fable-5-1[1m]", "claude-opus-5[1m]", "claude-fable-5[1m]", "claude-haiku-4-5-20251001"])
        fable = catalogue[0]
        self.assertEqual((fable.resolved, fable.display), ("claude-fable-5-1", "Claude Fable 5.1 · 上下文 1M"))
        self.assertEqual(fable.efforts, ("low", "medium", "high", "xhigh", "max"))
        haiku = catalogue[-1]
        self.assertEqual((haiku.resolved, haiku.efforts, haiku.display), (None, (), "Claude Haiku 4.5 · 上下文 200k"))
        self.assertEqual(catalogue[2].efforts, ("high",))
        self.assertEqual((fable.context_window, haiku.context_window), (1_000_000, 200_000))

    def test_find_ignores_the_1m_suffix_and_resolves_family_words(self) -> None:
        catalogue = parse_official_models(OFFICIAL)
        self.assertEqual(find(catalogue, "claude-fable-5-1").value, "claude-fable-5-1[1m]")
        self.assertEqual(find(catalogue, "Claude-Fable-5-1[1m]").value, "claude-fable-5-1[1m]")
        self.assertEqual(find(catalogue, "fable").value, "claude-fable-5-1[1m]")
        self.assertEqual(find(catalogue, "opus").value, "claude-opus-5[1m]")
        self.assertEqual(find(catalogue, "haiku").value, "claude-haiku-4-5-20251001")
        self.assertIsNone(find(catalogue, "sonnet"))
        self.assertIsNone(find(catalogue, "nope-5"))
        self.assertIsNone(find(catalogue, "claude"))

    def test_find_resolves_codex_family_words_to_the_newest(self) -> None:
        codex = [ModelInfo(value="gpt-6.1-sol", display="GPT-6.1-Sol", is_default=True),
                 ModelInfo(value="gpt-6-sol", display="GPT-6-Sol"),
                 ModelInfo(value="gpt-6-luna", display="GPT-6-Luna"),
                 ModelInfo(value="gpt-5.6-luna", display="GPT-5.6-Luna")]
        self.assertEqual(find(codex, "sol").value, "gpt-6.1-sol")
        self.assertEqual(find(codex, "LUNA").value, "gpt-6-luna")
        self.assertEqual(find(codex, "gpt-5.6-luna").value, "gpt-5.6-luna")
        self.assertIsNone(find(codex, "gpt"))
        self.assertIsNone(find(codex, "terra"))

    def test_family_word_takes_the_highest_version_whatever_the_order(self) -> None:
        ids = ["gpt-6.3-astra", "gpt-6.2-astra", "gpt-6-astra"]
        for order in (ids, list(reversed(ids)), ["gpt-6.2-astra", "gpt-6-astra", "gpt-6.3-astra"]):
            codex = [ModelInfo(value=value, display=value) for value in order]
            for word in ("astra", "Astra", " ASTRA "):
                self.assertEqual(find(codex, word).value, "gpt-6.3-astra", (order, word))
        nine_ten = [ModelInfo(value=v, display=v) for v in ("gpt-6.9-astra", "gpt-6.10-astra", "gpt-6-astra")]
        self.assertEqual(find(nine_ten, "astra").value, "gpt-6.10-astra")
        mixed = [ModelInfo(value=v, display=v) for v in ("gpt-6-luna", "gpt-6.1-sol", "gpt-5.6-luna", "gpt-6.2-sol", "gpt-6.1-luna")]
        self.assertEqual(find(mixed, "sol").value, "gpt-6.2-sol")
        self.assertEqual(find(mixed, "luna").value, "gpt-6.1-luna")

    def test_family_word_keeps_catalogue_order_where_ids_carry_no_version(self) -> None:
        claude = [ModelInfo(value="claude-opus-5-5", display="a"), ModelInfo(value="claude-opus-9-9", display="b")]
        self.assertEqual(find(claude, "opus").value, "claude-opus-5-5")
        mixed = [ModelInfo(value="gpt-6-astra", display="a"), ModelInfo(value="gpt-astra-preview", display="b"),
                 ModelInfo(value="gpt-6.3-astra", display="c")]
        self.assertEqual(find(mixed, "astra").value, "gpt-6-astra")

    def test_family_words_follow_a_version_in_catalogue_order(self) -> None:
        catalogue = [ModelInfo(value=v, display=v) for v in
                     ("gpt-6.3-astra", "gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.1-terra", "gpt-6-luna", "gpt-5.5")]
        self.assertEqual(family_words(catalogue), ["astra", "sol", "terra", "luna"])
        self.assertEqual(family_words(parse_official_models(OFFICIAL)), [])
        self.assertEqual(family_words([ModelInfo(value="gpt-5.5", display="x")]), [])

    def test_codex_catalogue_leaves_out_the_levels_not_offered(self) -> None:
        levels = ("low", "medium", "high", "xhigh", "max", "ultra", "persistent")
        (astra,) = parse_codex_models([{"id": "gpt-6.3-astra", "model": "gpt-6.3-astra", "displayName": "GPT-6.3-Astra",
                                        "supportedReasoningEfforts": [{"reasoningEffort": e, "description": e} for e in levels]}])
        self.assertEqual(astra.efforts, ("low", "medium", "high", "xhigh", "max", "ultra"))
        self.assertFalse(astra.supports("persistent"))
        (whole,) = parse_codex_models([{"id": "gpt-6.3-astra", "model": "gpt-6.3-astra", "displayName": "GPT-6.3-Astra",
                                        "supportedReasoningEfforts": [{"reasoningEffort": e, "description": e} for e in levels]}],
                                      every_level=True)
        self.assertEqual(whole.efforts, levels)
        self.assertTrue(whole.supports("persistent"))

    def test_find_still_prefers_the_cli_catalogues_own_aliases(self) -> None:
        cli = [ModelInfo(value="opus[1m]", display="Opus (1M context)", resolved="claude-opus-5[1m]"),
               ModelInfo(value="haiku", display="Haiku", resolved="claude-haiku-4-5-20251001")]
        self.assertEqual(find(cli, "opus").value, "opus[1m]")
        self.assertEqual(find(cli, "claude-opus-5").value, "opus[1m]")


AGY_MODELS = """gemini-4-argon-medium\tGemini 4 Argon (Medium)
gemini-4-argon-high\tGemini 4 Argon (High)
gemini-4-argon-low\tGemini 4 Argon (Low)
gemini-3.8-flash-high\tGemini 3.8 Flash (High)
gemini-3.8-flash-medium\tGemini 3.8 Flash (Medium)
gemini-3.8-flash-low\tGemini 3.8 Flash (Low)
claude-opus-5-5-low\tClaude Opus 5.5 (Low)
claude-opus-5-5-medium\tClaude Opus 5.5 (Medium)
claude-opus-5-5-high\tClaude Opus 5.5 (High)
claude-sonnet-5-5-low\tClaude Sonnet 5.5 (Low)
claude-sonnet-5-5-medium\tClaude Sonnet 5.5 (Medium)
claude-sonnet-5-5-high\tClaude Sonnet 5.5 (High)
gpt-oss-120b-medium\tGPT-OSS 120B (Medium)
"""


class AgyCatalogueTests(unittest.TestCase):
    def test_levels_are_grouped_under_the_base_and_full_ids_kept(self) -> None:
        catalogue = parse_agy_models("Fetching available models...\n" + AGY_MODELS)
        bases = [entry for entry in catalogue if entry.resolved is None]
        self.assertEqual([entry.value for entry in bases],
                         ["gemini-4-argon", "gemini-3.8-flash", "claude-opus-5-5", "claude-sonnet-5-5", "gpt-oss-120b"])
        self.assertEqual(bases[0].display, "Gemini 4 Argon")
        self.assertEqual(bases[0].efforts, ("medium", "high", "low"))
        self.assertEqual(bases[2].efforts, ("low", "medium", "high"))
        self.assertEqual(bases[4].efforts, ("medium",))
        self.assertEqual(catalogue[:5], bases)
        full = [entry for entry in catalogue if entry.resolved]
        self.assertEqual(len(full), 13)
        self.assertEqual((full[0].value, full[0].display, full[0].resolved), ("gemini-4-argon-medium", "Gemini 4 Argon (Medium)", "gemini-4-argon"))
        self.assertEqual(parse_agy_models("Fetching available models...\n\n"), [])

    def test_full_ids_carry_their_bases_levels_and_the_first_base_is_the_default(self) -> None:
        catalogue = parse_agy_models(AGY_MODELS)
        medium = find(catalogue, "gemini-4-argon-medium")
        self.assertEqual(medium.efforts, ("medium", "high", "low"))
        self.assertTrue(medium.supports("high"))
        self.assertFalse(medium.supports("xhigh"))
        self.assertEqual(find(catalogue, "gpt-oss-120b-medium").efforts, ("medium",))
        self.assertEqual([entry.value for entry in catalogue if entry.is_default], ["gemini-4-argon"])
        self.assertFalse(find(catalogue, "gemini-4-argon-medium").is_default)
        plain = parse_agy_models("some-model\tSome Model\n")
        self.assertEqual([(e.value, e.efforts, e.resolved, e.is_default) for e in plain], [("some-model", (), None, False)])
        self.assertFalse(plain[0].lookup_only)

    def test_full_ids_are_matched_but_not_listed(self) -> None:
        catalogue = parse_agy_models(AGY_MODELS)
        self.assertEqual([entry.value for entry in catalogue if not entry.lookup_only],
                         ["gemini-4-argon", "gemini-3.8-flash", "claude-opus-5-5", "claude-sonnet-5-5", "gpt-oss-120b"])
        self.assertTrue(find(catalogue, "claude-opus-5-5-high").lookup_only)

    def test_agy_base_strips_the_level_suffix_only(self) -> None:
        self.assertEqual(agy_base("gemini-4-argon-medium"), "gemini-4-argon")
        self.assertEqual(agy_base("gemini-4-argon"), "gemini-4-argon")
        self.assertEqual(agy_base(" claude-opus-5-5-high "), "claude-opus-5-5")
        self.assertEqual(agy_base("gpt-oss-120b"), "gpt-oss-120b")
        self.assertEqual(agy_base("gemini-3.8-flash-highway"), "gemini-3.8-flash-highway")

    def test_find_matches_bases_full_ids_and_family_words(self) -> None:
        catalogue = parse_agy_models(AGY_MODELS)
        self.assertEqual(find(catalogue, "claude-opus-5-5").value, "claude-opus-5-5")
        self.assertEqual(find(catalogue, "claude-opus-5-5-high").value, "claude-opus-5-5-high")
        self.assertEqual(find(catalogue, "opus").value, "claude-opus-5-5")
        self.assertEqual(find(catalogue, "argon").value, "gemini-4-argon")
        self.assertEqual(find(catalogue, "flash").value, "gemini-3.8-flash")
        self.assertIsNone(find(catalogue, "gemini"))
        self.assertIsNone(find(catalogue, "claude-opus-5-5-max"))

    def test_family_words_still_find_the_base_not_its_level_spellings(self) -> None:
        carbon = "gemini-4-carbon-high\tGemini 4 Carbon (High)\ngemini-4-carbon-low\tGemini 4 Carbon (Low)\n"
        catalogue = parse_agy_models(carbon + AGY_MODELS)
        for word in ("argon", "carbon", "flash", "opus", "sonnet", "oss"):
            first = next(e for e in catalogue if word in (e.resolved or e.value).split("-")[1:])
            self.assertIs(find(catalogue, word), first, word)
            self.assertFalse(first.lookup_only)


if __name__ == "__main__":
    unittest.main()
