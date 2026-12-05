from __future__ import annotations

import unittest
from unittest.mock import patch

from src.config import Config
from src.gemini.model_registry import (
    PUBLIC_GEMINI_BROWSER_MODEL_ID,
    canonical_reasoning_effort,
    gemini_thinking_level,
    is_auto_model,
    list_gemini_model_ids,
    normalize_token,
    register_discovered_gemini_models,
    resolve_gemini_model,
)


class GeminiModelRegistryTests(unittest.TestCase):
    def test_normalize_token(self) -> None:
        self.assertEqual(normalize_token("3.8 Flash"), "38flash")
        self.assertEqual(normalize_token("gemini-3.1-pro"), "gemini31pro")
        self.assertEqual(normalize_token("Extended thinking"), "extendedthinking")

    def test_list_gemini_model_ids(self) -> None:
        ids = list_gemini_model_ids()
        self.assertIn(PUBLIC_GEMINI_BROWSER_MODEL_ID, ids)
        for model in ("gemini-auto", "gemini-4-hydrogen", "gemini-4-neon", "gemini-4-carbon"):
            self.assertIn(model, ids)
        # Earlier ids stay accepted but are no longer advertised.
        for legacy in ("gemini-3.8-flash", "gemini-3.1-pro", "gemini-extended-thinking"):
            self.assertNotIn(legacy, ids)
            self.assertIsNotNone(resolve_gemini_model(legacy))

    def test_resolve_auto_model_ids_return_none(self) -> None:
        for model in ("", "auto", "default", "browser", PUBLIC_GEMINI_BROWSER_MODEL_ID, "catgpt-browser", "claude-browser", "gpt-4o", "gpt-4", "gpt-3.5-turbo"):
            self.assertIsNone(resolve_gemini_model(model))
            self.assertTrue(is_auto_model(model))


    def test_resolve_concrete_models(self) -> None:
        expected = {
            "gemini-auto": "Auto",
            "gemini-4-hydrogen": "4 Hydrogen",
            "gemini-4-neon": "4 Neon",
            "gemini-4-carbon": "4 Carbon",
            "Hydrogen": "4 Hydrogen",
            "Deeper analysis": "4 Neon",
        }
        for requested, label in expected.items():
            self.assertEqual(resolve_gemini_model(requested).ui_label, label, requested)

    def test_resolve_legacy_ids_to_closest_current_mode(self) -> None:
        for legacy in ("gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.5-flash-lite", "gemini-flash", "gemini-2.5-flash"):
            self.assertEqual(resolve_gemini_model(legacy).ui_label, "4 Hydrogen", legacy)
        for legacy in ("gemini-3.1-pro", "gemini-pro", "gemini-1.5-pro"):
            self.assertEqual(resolve_gemini_model(legacy).ui_label, "4 Neon", legacy)
        thinking = resolve_gemini_model("gemini-extended-thinking")
        self.assertEqual((thinking.ui_label, thinking.thinking_level), ("4 Neon", "High"))

    def test_configured_aliases_override_defaults_and_add_models(self) -> None:
        aliases = (
            "gemini-3.8-flash=Fast Mode|Fast,gemini-extended-thinking=Deep Mode|Thinking,"
            "gemini-custom=Experimental|Lab"
        )
        with patch.object(Config, "GEMINI_MODEL_ALIASES", aliases):
            overridden = resolve_gemini_model("gemini-3.8-flash")
            thinking = resolve_gemini_model("gemini-extended-thinking")
            custom = resolve_gemini_model("Lab")
            self.assertEqual(overridden.ui_label, "Fast Mode")
            self.assertEqual((thinking.ui_label, thinking.thinking_level), ("Deep Mode", "High"))
            self.assertEqual(custom.public_id, "gemini-custom")
            self.assertIn("gemini-custom", list_gemini_model_ids())

    def test_canonical_reasoning_effort(self) -> None:
        self.assertEqual(canonical_reasoning_effort("high"), "high")
        self.assertEqual(canonical_reasoning_effort("extended"), "extended")
        self.assertEqual(canonical_reasoning_effort("max"), "max")
        self.assertEqual(canonical_reasoning_effort("deep"), "extended")
        self.assertEqual(canonical_reasoning_effort("thinking"), "extended")
        self.assertEqual(canonical_reasoning_effort("complex"), "extended")
        self.assertEqual(canonical_reasoning_effort("low"), "low")
        self.assertEqual(canonical_reasoning_effort("none"), "none")
        self.assertEqual(canonical_reasoning_effort("disabled"), "none")
        self.assertEqual(canonical_reasoning_effort("medium"), "medium")
        self.assertEqual(canonical_reasoning_effort("standard"), "medium")
        self.assertIsNone(canonical_reasoning_effort("unknown-effort"))
        self.assertIsNone(canonical_reasoning_effort(None))

    def test_reasoning_effort_maps_to_thinking_level_not_model(self) -> None:
        self.assertIsNone(resolve_gemini_model("gemini-browser", reasoning_effort="high"))
        self.assertEqual(resolve_gemini_model("gemini-4-hydrogen", reasoning_effort="high").ui_label, "4 Hydrogen")
        levels = {effort: gemini_thinking_level(effort) for effort in ("none", "low", "medium", "standard", "high", "xhigh", "thinking")}
        self.assertEqual(
            levels,
            {"none": "Low", "low": "Low", "medium": "Medium", "standard": "Medium", "high": "High", "xhigh": "High", "thinking": "High"},
        )
        self.assertEqual(gemini_thinking_level(None), "")
        self.assertEqual(gemini_thinking_level("unknown"), "")

    def test_discovery_skips_rows_with_known_model_below_description(self) -> None:
        rows = ["Everyday help\n4 Hydrogen", "Auto\nAdapts to your needs"]
        self.assertEqual(register_discovered_gemini_models(rows), [])

    def test_register_discovered_models(self) -> None:
        discovered = register_discovered_gemini_models(["Custom Gemini Model\nCustom Subtitle"])
        self.assertIn("gemini-custom-gemini-model", discovered)
        self.assertIn("gemini-custom-gemini-model", list_gemini_model_ids())

        resolved = resolve_gemini_model("gemini-custom-gemini-model")
        self.assertIsNotNone(resolved)
        self.assertEqual(resolved.ui_label, "Custom Gemini Model")


if __name__ == "__main__":
    unittest.main()
