"""
Model registry helpers for browser-backed Gemini model switching.

Maps public API model IDs (e.g. gemini-4-hydrogen, gemini-4-neon) to the visible
labels shown in Gemini's model picker (button[data-test-id="bard-mode-menu-button"]).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace

from src.config import Config

PUBLIC_GEMINI_BROWSER_MODEL_ID = "gemini-browser"

_AUTO_MODEL_IDS = {
    "",
    "auto",
    "default",
    "browser",
    "gemini",
    PUBLIC_GEMINI_BROWSER_MODEL_ID,
    "mimicgate-browser",
    "catgpt-browser",
    "claude-browser",
    "gpt-4o",
    "gpt-4o-mini",
    "gpt-4",
    "gpt-3.5-turbo",
}


def is_auto_model(model_id: str | None) -> bool:
    """Return True if the requested model means 'use default browser model'."""
    if not model_id:
        return True
    return model_id.strip().lower() in _AUTO_MODEL_IDS


@dataclass(frozen=True)
class GeminiModelOption:
    """A public API model ID paired with the Gemini UI label to select."""

    public_id: str
    ui_label: str
    alternate_labels: tuple[str, ...] = ()
    # Thinking level implied by the id when the request sends no reasoning effort.
    thinking_level: str = ""
    # Unlisted ids stay accepted for existing clients but are not advertised.
    listed: bool = True

    @property
    def ui_labels(self) -> tuple[str, ...]:
        return (self.ui_label, *self.alternate_labels)


# On December 19, 2026 some accounts showed the Everyday help row as "Helium" instead of
# "4 Hydrogen"; accept either so gemini-4-hydrogen keeps selecting the everyday mode.
_HYDROGEN = ("4 Hydrogen", ("Hydrogen", "Everyday help", "Helium"))
_NEON = ("4 Neon", ("Neon", "Deeper analysis"))


def _legacy(public_id: str, target: tuple[str, tuple[str, ...]], thinking_level: str = "") -> GeminiModelOption:
    return GeminiModelOption(public_id, target[0], target[1], thinking_level=thinking_level, listed=False)


# Mode picker checked on December 4, 2026: Auto, 4 Hydrogen (Everyday help),
# 4 Neon (Deeper analysis) and 4 Carbon (Code & complex work, an Ultra upsell on
# some plans), plus a separate Thinking level submenu (Low, Medium, High).
DEFAULT_GEMINI_MODELS: tuple[GeminiModelOption, ...] = (
    GeminiModelOption("gemini-auto", "Auto", ("Adapts to your needs",)),
    GeminiModelOption("gemini-4-hydrogen", *_HYDROGEN),
    GeminiModelOption("gemini-4-neon", *_NEON),
    GeminiModelOption("gemini-4-carbon", "4 Carbon", ("Carbon", "Code & complex work")),
    # Earlier ids, mapped to the closest current mode.
    _legacy("gemini-3.8-flash", _HYDROGEN),
    _legacy("gemini-3.6-flash", _HYDROGEN),
    _legacy("gemini-3.5-flash-lite", _HYDROGEN),
    _legacy("gemini-flash", _HYDROGEN),
    _legacy("gemini-2.0-flash", _HYDROGEN),
    _legacy("gemini-1.5-flash", _HYDROGEN),
    _legacy("gemini-3.1-pro", _NEON),
    _legacy("gemini-pro", _NEON),
    _legacy("gemini-1.5-pro", _NEON),
    _legacy("gemini-extended-thinking", _NEON, thinking_level="High"),
)

_THINKING_LEVEL_BY_EFFORT = {
    "none": "Low",
    "minimal": "Low",
    "low": "Low",
    "medium": "Medium",
    "high": "High",
    "xhigh": "High",
    "extended": "High",
    "max": "High",
    "ultra": "High",
}


REASONING_EFFORT_ORDER = ("none", "minimal", "low", "medium", "high", "xhigh", "extended", "max", "ultra")

_REASONING_ALIASES = {
    "off": "none",
    "disabled": "none",
    "min": "minimal",
    "med": "medium",
    "standard": "medium",
    "deep": "extended",
    "thinking": "extended",
    "complex": "extended",
}

_discovered_models: list[GeminiModelOption] = []


def _configured_models() -> tuple[GeminiModelOption, ...]:
    """Apply GEMINI_MODEL_ALIASES overrides and include custom model IDs."""
    configured: dict[str, tuple[str, ...]] = {}
    for entry in (Config.GEMINI_MODEL_ALIASES or "").split(","):
        public_id, separator, raw_labels = entry.partition("=")
        labels = tuple(label.strip() for label in raw_labels.split("|") if label.strip())
        if separator and public_id.strip() and labels:
            configured[public_id.strip().lower()] = labels

    models: list[GeminiModelOption] = []
    known_ids: set[str] = set()
    for model in DEFAULT_GEMINI_MODELS:
        labels = configured.get(model.public_id)
        models.append(replace(model, ui_label=labels[0], alternate_labels=labels[1:]) if labels else model)
        known_ids.add(model.public_id)
    for public_id, labels in configured.items():
        if public_id not in known_ids:
            models.append(GeminiModelOption(public_id, labels[0], labels[1:]))
    return tuple(models) + tuple(_discovered_models)


def canonical_reasoning_effort(value: str | None, *, substring: bool = False) -> str | None:
    """Normalize user-facing reasoning effort tokens to canonical names."""
    if not value:
        return None
    raw = value.strip().lower()
    if raw in _REASONING_ALIASES:
        return _REASONING_ALIASES[raw]
    if raw in REASONING_EFFORT_ORDER:
        return raw
    if substring:
        for name in REASONING_EFFORT_ORDER:
            if name in raw:
                return name
        for alias, target in _REASONING_ALIASES.items():
            if alias in raw:
                return target
    return None


def register_discovered_gemini_models(labels: list[str]) -> list[str]:
    """Register dynamically discovered models from the active Gemini browser UI."""
    added_ids: list[str] = []
    known_labels = {
        normalize_token(label)
        for model in _configured_models()
        for label in model.ui_labels
    }

    for label in labels:
        lines = [line.strip() for line in (label or "").splitlines() if line.strip()]
        first_line = lines[0] if lines else ""
        norm = normalize_token(first_line)
        # Current rows put a description above the model name; skip a row if any line is known.
        if not norm or any(normalize_token(line) in known_labels for line in lines):
            continue

        slug = re.sub(r"[^a-z0-9.]+", "-", first_line.lower()).strip("-")
        public_id = f"gemini-{slug}" if not slug.startswith("gemini-") else slug
        opt = GeminiModelOption(
            public_id=public_id,
            ui_label=first_line,
            alternate_labels=(first_line, label.strip()),
        )
        _discovered_models.append(opt)
        known_labels.add(norm)
        added_ids.append(public_id)

    return added_ids


def normalize_token(value: str) -> str:
    """Normalize model tokens for resilient comparison."""
    return re.sub(r"[^a-z0-9]+", "", (value or "").strip().lower())


def list_gemini_model_ids() -> tuple[str, ...]:
    """Return all public model IDs supported by the Gemini provider."""
    all_models = _configured_models()
    seen: set[str] = set()
    unique_ids: list[str] = [PUBLIC_GEMINI_BROWSER_MODEL_ID]
    for m in all_models:
        if m.listed and m.public_id not in seen:
            seen.add(m.public_id)
            unique_ids.append(m.public_id)
    return tuple(unique_ids)


def gemini_thinking_level(reasoning_effort: str | None) -> str:
    """Map a request reasoning effort to Gemini's Thinking level label (Low/Medium/High)."""
    return _THINKING_LEVEL_BY_EFFORT.get(canonical_reasoning_effort(reasoning_effort) or "", "")


def resolve_gemini_model(
    requested_model: str | None,
    reasoning_effort: str | None = None,
) -> GeminiModelOption | None:
    """
    Resolve a requested model ID to a GeminiModelOption.

    Returns None if the requested model means 'use whatever is currently selected in browser'.
    Reasoning effort no longer selects a model: Gemini exposes it as a separate Thinking level
    (see gemini_thinking_level). The argument is kept for compatibility.
    """
    if is_auto_model(requested_model):
        return None

    all_models = _configured_models()
    cleaned = (requested_model or "").strip().lower()
    norm_req = normalize_token(cleaned)

    def by_public_id(public_id: str) -> GeminiModelOption | None:
        return next((model for model in all_models if model.public_id == public_id), None)

    # 1. Exact match by public_id
    for model in all_models:
        if model.public_id == cleaned or normalize_token(model.public_id) == norm_req:
            return model

    # 2. Match by ui_label or alternate_labels
    for model in all_models:
        for label in model.ui_labels:
            if normalize_token(label) == norm_req:
                return model

    # 3. Loose names from older clients
    if "thinking" in norm_req:
        return by_public_id("gemini-extended-thinking")
    if "pro" in norm_req:
        return by_public_id("gemini-pro")
    if "flash" in norm_req or "lite" in norm_req:
        return by_public_id("gemini-flash")

    return None
