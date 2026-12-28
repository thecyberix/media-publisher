"""Per-cue RAG translator for English→Bulgarian subtitles (OpenAI + Anthropic)."""
from __future__ import annotations

import base64
import json
import mimetypes
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

import requests

from catalog_parser.translation.index import CorpusHit
from catalog_parser.translation.srt import Cue, parse_srt, write_srt

Provider = Literal["openai", "anthropic"]

DEFAULT_OPENAI_MODEL = "gpt-4o-mini"
DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"
DEFAULT_ANTHROPIC_MODEL = "claude-sonnet-5-5"
CAPTION_ANTHROPIC_MODEL = "claude-sonnet-5-6"
DEFAULT_ANTHROPIC_BASE_URL = "https://api.anthropic.com"
DEFAULT_ANTHROPIC_VERSION = "2023-06-01"
DEFAULT_TOP_K = 8
DEFAULT_BATCH_SIZE = 5
DEFAULT_TEMPERATURE = 0.2
DEFAULT_MAX_TOKENS = 4096

# Back-compat aliases used by older imports / docs.
DEFAULT_MODEL = DEFAULT_OPENAI_MODEL
DEFAULT_BASE_URL = DEFAULT_OPENAI_BASE_URL

def _target_language_name() -> str:
    from media_publisher.languages import selected_language

    return selected_language().name


def _ingest_config():
    from media_publisher.languages import selected_language

    return selected_language().require_ingest()


def system_prompt() -> str:
    name = _target_language_name()
    return (
        "You are a professional subtitle translator for Sadhguru / Isha content. "
        f"Translate English cues into natural {name} that matches the spiritual, "
        "spoken register of the provided example translations. Preserve meaning; "
        "do not add explanations. Return only the requested output format."
    )


def subtitle_format_rules() -> str:
    ingest = _ingest_config()
    return (
        "Formatting rules:\n"
        "- Do not insert line breaks unless the English text itself contains a "
        "line break.\n"
        f"- Use { _target_language_name() } quotation marks "
        f"{ingest.quote_open}…{ingest.quote_close} (not ASCII \"). "
        f"If this cue opens a quotation, include {ingest.quote_open}. "
        f"If this cue closes a quotation that began earlier, end with {ingest.quote_close}.\n"
        "- When previous/next subtitle context is provided, keep the wording "
        "continuous with that dialogue; translate only the English marked for "
        "translation."
    )


def metadata_title_system_prompt() -> str:
    name = _target_language_name()
    return (
        "You are a professional YouTube metadata translator for Sadhguru / Isha "
        f"content. Translate English video titles into natural {name} that matches "
        "the tone and phrasing of the provided example title translations. Keep "
        "titles concise and YouTube-ready. Preserve meaning; do not add explanations. "
        f"Return only the {name} title text."
    )


def metadata_description_system_prompt() -> str:
    name = _target_language_name()
    return (
        "You are a professional YouTube metadata translator for Sadhguru / Isha "
        f"content. Translate English video descriptions into natural {name} that "
        "matches the tone of the provided example description translations. Preserve "
        "paragraph breaks. Do not invent links, hashtags, or calls to action that are "
        "not in the source. Preserve meaning; do not add explanations. Return only "
        f"the {name} description text."
    )


def caption_layout_instructions() -> str:
    """Tell the model to match the English caption's case and line arrangement."""
    return (
        "Return the translation already formatted like the English caption. "
        "Follow its line arrangement: words that sit together on an English "
        "line stay together on the corresponding translated line, in the same "
        "order. Do not join separate English rows into one line, and do not "
        "split one English row onto extra lines. "
        "Match the capitalization of each English line as printed. A line "
        "written in ALL CAPITALS is translated in ALL CAPITALS. Where the "
        "English capitalizes a word, capitalize the corresponding word. Where "
        "the English leaves a word lowercase, leave the corresponding word "
        "lowercase, including a short function word that starts the line. Do "
        "not capitalize a word only because it begins the line."
    )


def metadata_caption_system_prompt() -> str:
    name = _target_language_name()
    return (
        "You are a professional thumbnail caption translator for Sadhguru / Isha "
        f"content. Translate English overlay caption lines into natural {name} that "
        "matches the tone and phrasing of the provided example title translations. "
        "Keep the same subject as the English. If the English asks about a named "
        "person, the translation asks about that person. Address the reader only "
        "when the English addresses the reader. Keep proper names. A name split "
        "across rows is still one name: translate it once. Do not add words or "
        "lines just so the translation has the same number of lines as the "
        "English. Rows \"Experience\" / \"Living\" / \"Mukti\" are "
        "\"Изживейте\" / \"Мукти\". When a source row is translated, keep "
        "that translation on its own line. Rows \"Fermented\" / \"Foods\" stay "
        "\"Ферментирали\" / \"Храни\". "
        f"{caption_layout_instructions()} "
        "Do not add credits, hashtags, logos, notes, alternatives, corrections, "
        "or a second draft. Return only the "
        f"{name} caption text."
    )

CAPTION_EXTRACT_PROMPT = (
    "Extract only the designed English thumbnail caption from this image.\n"
    "The caption is the main title/headline overlay that should be translated. "
    "Do not return every string on the image.\n"
    "Return ONLY JSON: "
    '{"caption": ["Line one", "Line two"], "ignored": ["other overlay"]}.\n'
    "caption: one entry per visually separate row of that caption block, top to "
    "bottom. A multi-line title is still the caption. Keep each row as its own "
    "entry. Do not join stacked rows into one line, even when they form a "
    "single phrase or sentence. A row break on the design is a line break in "
    "the output. "
    "A proper name inside the headline is part of the caption. Keep it in "
    "caption. Do not move it to ignored.\n"
    "ignored: additional overlay that is not the caption (speaker or guest "
    "credits that sit apart from the headline, dates, locations, campaign "
    "slogans or stamps, quotes that are not the caption, lower-thirds, "
    "burned-in subtitles, logos, watermarks, channel names, UI chrome). A "
    "standalone Sadhguru signature is ignored, not caption: a line that only "
    "says Sadhguru, with optional punctuation. A question such as "
    "\"Sadhguru?\" and any longer line that mentions Sadhguru stay in "
    "caption. A vertical series label along the side edge is ignored, not "
    "caption: the series name (for example \"Wisdom Bomb\") and its episode "
    "number (for example \"09\", \"11\", \"12\"), including when dots or a "
    "rotation separate them.\n"
    "Copy the capitalization of each caption line exactly as printed. If a "
    "line is entirely in capital letters, return that line entirely in capital "
    "letters. Do not rewrite it in title case.\n"
    'If there is no designed caption, return {"caption": [], "ignored": []}.'
)

CANVA_COVER_EXTRACT_PROMPT = (
    "Extract every designed English text overlay on this Canva cover, top to "
    "bottom.\n"
    "Include the full title, every subtitle, and any other wording that is part "
    "of the design. Do not omit smaller, secondary, or differently styled lines.\n"
    "Each visually separate row is its own caption entry. Do not join stacked "
    "rows into one line, even when they form a single phrase or sentence. A "
    "row break on the design is a line break in the output.\n"
    "Skip non-design chrome (browser UI, buttons, share-page labels such as "
    '"View template" or "Designed with Canva"). Also skip a vertical series '
    "label along the side edge: the series name (for example \"Wisdom Bomb\") "
    "and its episode number (for example \"09\", \"11\", \"12\"). Put that "
    "side text in ignored. It is not part of the caption. Also skip a "
    "standalone Sadhguru signature: a line that only says Sadhguru, with "
    "optional punctuation. Put that signature in ignored. A question such as "
    "\"Sadhguru?\" and any longer line that mentions Sadhguru stay in "
    "caption.\n"
    "Return ONLY JSON: "
    '{"caption": ["Line one", "Line two"], "ignored": []}.\n'
    "caption: all designed cover lines in visual order. Copy the capitalization "
    "of each line exactly as printed. If a line is entirely in capital letters, "
    "return that line entirely in capital letters. Do not rewrite it in title "
    "case.\n"
    "ignored: leave empty unless a line is clearly UI chrome rather than design "
    "text.\n"
    'If there is no designed text, return {"caption": [], "ignored": []}.'
)

# Reel/Short subtitles are always displayed in ALL CAPS; long-form Video uses
# normal (sentence) capitalization.
ALL_CAPS_RECORD_TYPES = frozenset({"reel", "short"})
DEFAULT_METADATA_TOP_K = 8
DEFAULT_METADATA_TITLE_MAX_TOKENS = 256
# Caption translation uses Sonnet 5.6, whose thinking counts toward max_tokens.
DEFAULT_METADATA_CAPTION_MAX_TOKENS = 4096
CAPTION_CASE_ATTEMPTS = 3
_CAPTION_WORD_RE = re.compile(r"[^\W\d_]+", re.UNICODE)


def requires_all_caps(record_type: str | None) -> bool:
    if not record_type or not str(record_type).strip():
        return False
    return str(record_type).strip().casefold() in ALL_CAPS_RECORD_TYPES


def apply_translation_casing(text: str, record_type: str | None) -> str:
    """Enforce display casing: ALL CAPS for Reel/Short; unchanged otherwise."""
    if requires_all_caps(record_type):
        return text.upper()
    return text


def _casing_instruction(record_type: str | None) -> str:
    if requires_all_caps(record_type):
        return (
            "Capitalization: write the "
            f"{_target_language_name()} translation in ALL CAPS "
            "(uppercase letters only for letters)."
        )
    if record_type and str(record_type).strip().casefold() == "video":
        return (
            "Capitalization: use normal sentence capitalization "
            "(not ALL CAPS)."
        )
    return ""


class RetrievalIndex(Protocol):
    def retrieve(self, query_en: str, k: int = 8) -> list[CorpusHit]: ...


@dataclass(frozen=True)
class ChatConfig:
    api_key: str
    provider: Provider = "openai"
    base_url: str = DEFAULT_OPENAI_BASE_URL
    model: str = DEFAULT_OPENAI_MODEL
    temperature: float = DEFAULT_TEMPERATURE
    max_tokens: int = DEFAULT_MAX_TOKENS
    timeout_seconds: float = 120.0
    anthropic_version: str = DEFAULT_ANTHROPIC_VERSION
    caption_model: str | None = None
    caption_max_tokens: int | None = None


# Back-compat name for callers/tests that still import OpenAIChatConfig.
OpenAIChatConfig = ChatConfig


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _first_env(*names: str, default: str = "") -> str:
    for name in names:
        value = _env(name)
        if value:
            return value
    return default


_DISABLED_PROVIDERS = frozenset(
    {"none", "off", "disabled", "false", "0", "no"}
)


def translation_provider_disabled() -> bool:
    settings = translation_settings_from_env()
    if settings is None or not settings.provider:
        return True
    return settings.provider in _DISABLED_PROVIDERS


def translation_api_key_configured() -> bool:
    return bool(
        _env("TRANSLATION_API_KEY")
        or _env("ANTHROPIC_API_KEY")
        or _env("OPENAI_API_KEY")
    )


@dataclass(frozen=True)
class TranslationSettings:
    provider: str = ""
    model: str | None = None
    max_tokens: int | None = None
    caption_model: str | None = None
    caption_max_tokens: int | None = None


def _translation_model_entry(value: Any, *, key: str) -> tuple[str | None, int | None]:
    if isinstance(value, str):
        model = value.strip()
        if not model:
            raise RuntimeError(f"TRANSLATION_JSON {key} model is empty")
        return model, None
    if not isinstance(value, dict):
        raise RuntimeError(
            f"TRANSLATION_JSON {key} must be a model name or an object "
            'with "model" and "max_tokens"'
        )
    unknown = set(value) - {"model", "max_tokens"}
    if unknown:
        raise RuntimeError(
            f"TRANSLATION_JSON {key} has unknown keys: {', '.join(sorted(unknown))}"
        )
    model = None
    if "model" in value:
        raw_model = value.get("model")
        if not isinstance(raw_model, str) or not raw_model.strip():
            raise RuntimeError(f"TRANSLATION_JSON {key}.model must be a model name")
        model = raw_model.strip()
    max_tokens = None
    if "max_tokens" in value:
        raw_tokens = value.get("max_tokens")
        if isinstance(raw_tokens, bool) or not isinstance(raw_tokens, int) or raw_tokens < 1:
            raise RuntimeError(
                f"TRANSLATION_JSON {key}.max_tokens must be a positive integer"
            )
        max_tokens = raw_tokens
    if model is None and max_tokens is None:
        raise RuntimeError(
            f"TRANSLATION_JSON {key} must set model, max_tokens, or both"
        )
    return model, max_tokens


def translation_settings_from_env() -> TranslationSettings | None:
    """Read TRANSLATION_JSON for the provider, models, and output caps.

    Example:
    {"provider": "anthropic",
     "default": {"model": "claude-sonnet-5-5", "max_tokens": 4096},
     "caption": {"model": "claude-sonnet-5-6", "max_tokens": 4096}}
    """
    raw = _env("TRANSLATION_JSON")
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            "TRANSLATION_JSON must be JSON with provider, default, and caption settings"
        ) from exc
    if not isinstance(parsed, dict):
        raise RuntimeError(
            "TRANSLATION_JSON must be a JSON object with provider, default, and caption settings"
        )
    unknown = set(parsed) - {"provider", "default", "caption"}
    if unknown:
        raise RuntimeError(
            "TRANSLATION_JSON has unknown keys: " + ", ".join(sorted(unknown))
        )
    provider = ""
    if "provider" in parsed:
        raw_provider = parsed.get("provider")
        if not isinstance(raw_provider, str) or not raw_provider.strip():
            raise RuntimeError("TRANSLATION_JSON provider must be a provider name")
        provider = raw_provider.strip().casefold()
    model = None
    max_tokens = None
    caption_model = None
    caption_max_tokens = None
    if "default" in parsed:
        model, max_tokens = _translation_model_entry(parsed["default"], key="default")
    if "caption" in parsed:
        caption_model, caption_max_tokens = _translation_model_entry(
            parsed["caption"], key="caption"
        )
    return TranslationSettings(
        provider=provider,
        model=model,
        max_tokens=max_tokens,
        caption_model=caption_model,
        caption_max_tokens=caption_max_tokens,
    )


def chat_config_from_env() -> ChatConfig:
    """
    Resolve chat provider from env.

    Shared names (preferred): TRANSLATION_JSON and TRANSLATION_API_KEY.

    TRANSLATION_JSON holds the provider and the default and caption models
    with their output caps. Provider-prefixed names still work as fallbacks
    for the default model. Requests always go to the official Anthropic or
    OpenAI host.

    A missing TRANSLATION_JSON, or provider none, disables AI translation.
    """
    settings = translation_settings_from_env()
    if settings is None or settings.provider in _DISABLED_PROVIDERS or not settings.provider:
        raise RuntimeError(
            "TRANSLATION_JSON provider is unset or none, which disables AI translation"
        )
    provider_raw = settings.provider
    common_key = _env("TRANSLATION_API_KEY")
    anthropic_key = _env("ANTHROPIC_API_KEY")
    openai_key = _env("OPENAI_API_KEY")

    if provider_raw in {"anthropic", "claude"}:
        provider: Provider = "anthropic"
    elif provider_raw in {"openai", "open-ai"}:
        provider = "openai"
    else:
        raise RuntimeError(
            "Set TRANSLATION_JSON provider to anthropic or openai for translation, "
            "or omit it to skip AI translation"
        )

    max_tokens = settings.max_tokens or DEFAULT_MAX_TOKENS

    if provider == "anthropic":
        api_key = common_key or anthropic_key
        if not api_key:
            raise RuntimeError(
                "TRANSLATION_API_KEY is required for Anthropic translation"
            )
        model = settings.model or _env("ANTHROPIC_MODEL") or DEFAULT_ANTHROPIC_MODEL
        return ChatConfig(
            api_key=api_key,
            provider="anthropic",
            base_url=DEFAULT_ANTHROPIC_BASE_URL,
            model=model,
            max_tokens=max_tokens,
            caption_model=settings.caption_model or CAPTION_ANTHROPIC_MODEL,
            caption_max_tokens=settings.caption_max_tokens
            or DEFAULT_METADATA_CAPTION_MAX_TOKENS,
        )

    api_key = common_key or openai_key
    if not api_key:
        raise RuntimeError(
            "TRANSLATION_API_KEY is required for OpenAI-compatible translation"
        )
    model = settings.model or _env("OPENAI_MODEL") or DEFAULT_OPENAI_MODEL
    return ChatConfig(
        api_key=api_key,
        provider="openai",
        base_url=DEFAULT_OPENAI_BASE_URL,
        model=model,
        max_tokens=max_tokens,
        caption_model=settings.caption_model or model,
        caption_max_tokens=settings.caption_max_tokens
        or DEFAULT_METADATA_CAPTION_MAX_TOKENS,
    )


def _caption_nonempty_lines(text: str) -> list[str]:
    return [
        line.strip()
        for line in (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
        if line.strip()
    ]


def _separate_matching_source_lines(
    src_lines: list[str],
    tr_lines: list[str],
) -> list[str]:
    """Split a merged translation so one-word source rows get their own line.

    Only words already in the translation are used. A row that was not
    translated on its own, such as \"Living\" inside \"Living Mukti\", does not
    gain a line. Lines whose word counts differ from the English are left as
    the model wrote them.
    """
    if len(tr_lines) >= len(src_lines):
        return tr_lines
    head = tr_lines[:-1]
    covered = src_lines[len(head) :]
    tail_words = tr_lines[-1].split()
    if not covered or not tail_words:
        return tr_lines

    split_at = len(covered)
    while split_at > 0 and len(covered[split_at - 1].split()) == 1:
        split_at -= 1
    single_count = len(covered) - split_at
    if single_count == 0:
        return tr_lines
    prefix_lines = covered[:split_at]
    if len(prefix_lines) > 1:
        return tr_lines
    if prefix_lines:
        if len(tail_words) <= single_count:
            return tr_lines
        prefix = " ".join(tail_words[:-single_count])
        return head + [prefix, *tail_words[-single_count:]]
    if len(tail_words) != single_count:
        return tr_lines
    return head + tail_words


def match_source_newlines(source: str, translation: str) -> str:
    """Keep the translation's line breaks, then restore source rows when possible.

    A single-line English source is joined into one line. When the English has
    several lines, translated rows that correspond to separate one-word source
    rows are split apart. Words are not added, and lines are not reflowed to
    match the English word count.
    """
    src = (source or "").replace("\r\n", "\n").replace("\r", "\n")
    tr = (translation or "").replace("\r\n", "\n").replace("\r", "\n")
    tr_lines = _caption_nonempty_lines(tr)
    if not tr_lines:
        return ""
    src_lines = _caption_nonempty_lines(src)
    if len(src_lines) <= 1:
        return " ".join(tr_lines)
    return "\n".join(_separate_matching_source_lines(src_lines, tr_lines))


def _ensure_bg_opening_quote(text: str) -> str:
    quote_open, quote_close = _ingest_config().quote_open, _ingest_config().quote_close
    if quote_open in text:
        return text
    cleaned = (
        text.replace('"', "")
        .replace(quote_close, "")
        .replace(quote_open, "")
    )
    for marker in (": ", ", "):
        idx = cleaned.find(marker)
        if idx >= 0:
            at = idx + len(marker)
            return cleaned[:at] + quote_open + cleaned[at:]
    return quote_open + cleaned


def _ensure_bg_closing_quote(text: str) -> str:
    quote_open, quote_close = _ingest_config().quote_open, _ingest_config().quote_close
    cleaned = text.replace('"', "").rstrip()
    cleaned = normalize_bg_quote_punctuation(cleaned)
    if quote_close in cleaned:
        return cleaned
    if cleaned.endswith(quote_open):
        return cleaned + quote_close
    return cleaned + quote_close


def normalize_bg_quote_punctuation(text: str) -> str:
    """Move sentence punctuation inside closing quotes."""
    if not text:
        return text
    quote_close = _ingest_config().quote_close
    fixed = re.sub(r'"([?!….])', rf"\1{quote_close}", text)
    return re.sub(
        rf"{re.escape(quote_close)}([?!….])",
        rf"\1{quote_close}",
        fixed,
    )


def _english_quote_count(text: str) -> int:
    ingest = _ingest_config()
    marks = '"“„”' + ingest.quote_open + ingest.quote_close
    return sum((text or "").count(ch) for ch in dict.fromkeys(marks))


def repair_bulgarian_quotes(
    sources: list[str],
    translations: list[str],
) -> list[str]:
    """
    Pair Bulgarian „…“ across subtitle fragments split by Smartcat.

    English ASR often splits one quoted utterance across segments
    (opens with \" in segment N, closes in N+1).
    """
    if len(sources) != len(translations):
        raise ValueError("sources and translations must be the same length")
    quote_open = False
    out: list[str] = []
    for source, translation in zip(sources, translations):
        quote_count = _english_quote_count(source)
        ends_open = quote_open ^ (quote_count % 2 == 1)
        bg = (translation or "").replace('"', "")
        started_open = quote_open
        if not started_open and ends_open:
            bg = _ensure_bg_opening_quote(bg)
        if started_open and not ends_open:
            bg = _ensure_bg_closing_quote(bg)
        if not started_open and not ends_open and quote_count >= 2:
            # Opens and closes within the same fragment.
            bg = _ensure_bg_opening_quote(bg)
            bg = _ensure_bg_closing_quote(bg)
        quote_open = ends_open
        out.append(normalize_bg_quote_punctuation(bg))
    if quote_open and out:
        out[-1] = _ensure_bg_closing_quote(out[-1])
        out[-1] = normalize_bg_quote_punctuation(out[-1])
    return out


def polish_subtitle_translations(
    sources: list[str],
    translations: list[str],
) -> list[str]:
    """Apply newline + quote fixes after model translation."""
    if len(sources) != len(translations):
        raise ValueError("sources and translations must be the same length")
    lined = [
        match_source_newlines(source, text)
        for source, text in zip(sources, translations)
    ]
    return repair_bulgarian_quotes(sources, lined)


def format_examples(examples: list[CorpusHit]) -> str:
    if not examples:
        return "(no examples retrieved)"
    lines: list[str] = []
    for index, hit in enumerate(examples, start=1):
        lines.append(f"{index}. EN: {hit.en}")
        lines.append(f"   BG: {hit.bg}")
    return "\n".join(lines)


def build_single_cue_messages(
    cue_en: str,
    examples: list[CorpusHit],
    *,
    record_type: str | None = None,
    previous_en: str | None = None,
    next_en: str | None = None,
) -> list[dict[str, str]]:
    casing = _casing_instruction(record_type)
    casing_block = f"\n{casing}\n" if casing else "\n"
    context_parts: list[str] = []
    if previous_en and previous_en.strip():
        context_parts.append(
            f"Previous subtitle (context only):\n{previous_en.strip()}"
        )
    if next_en and next_en.strip():
        context_parts.append(
            f"Next subtitle (context only):\n{next_en.strip()}"
        )
    context_block = ("\n\n".join(context_parts) + "\n\n") if context_parts else ""
    name = _target_language_name()
    ingest = _ingest_config()
    user = (
        f"Translate the English subtitle cue into {name}.\n\n"
        f"{subtitle_format_rules()}\n\n"
        f"Examples from prior Sadhguru translations:\n{format_examples(examples)}\n\n"
        f"{context_block}"
        f"English to translate:\n{cue_en}\n"
        f"{casing_block}"
        f"Respond with {name} translation text only."
    )
    return [
        {"role": "system", "content": system_prompt()},
        {"role": "user", "content": user},
    ]


def build_batch_messages(
    cues: list[str],
    examples_per_cue: list[list[CorpusHit]],
    *,
    record_type: str | None = None,
    previous_en: str | None = None,
    next_en: str | None = None,
    all_document_cues: list[str] | None = None,
    batch_start: int = 0,
) -> list[dict[str, str]]:
    blocks: list[str] = []
    doc = all_document_cues or cues
    for offset, (cue_en, examples) in enumerate(zip(cues, examples_per_cue)):
        absolute = batch_start + offset
        prev = (
            doc[absolute - 1]
            if absolute > 0
            else previous_en
        )
        nxt = (
            doc[absolute + 1]
            if absolute + 1 < len(doc)
            else next_en
        )
        context_parts: list[str] = []
        if prev and str(prev).strip():
            context_parts.append(
                f"Previous subtitle (context only):\n{str(prev).strip()}"
            )
        if nxt and str(nxt).strip():
            context_parts.append(
                f"Next subtitle (context only):\n{str(nxt).strip()}"
            )
        context_block = (
            ("\n".join(context_parts) + "\n") if context_parts else ""
        )
        blocks.append(
            f"### Cue {offset + 1}\n"
            f"{context_block}"
            f"Examples:\n{format_examples(examples)}\n"
            f"English to translate:\n{cue_en}"
        )
    casing = _casing_instruction(record_type)
    casing_block = f"\n{casing}\n" if casing else "\n"
    name = _target_language_name()
    ingest = _ingest_config()
    user = (
        f"Translate each English subtitle cue into {name}.\n"
        "Use the examples for that cue when choosing wording and register.\n\n"
        f"{subtitle_format_rules()}\n\n"
        + "\n\n".join(blocks)
        + casing_block
        + f"Respond with a JSON array of strings, one {name} translation per cue, "
        "in the same order. No markdown fences. "
        "If a translation contains double quotes, escape them as \\\". "
        f"Prefer {name} quotation marks {ingest.quote_open}…{ingest.quote_close} "
        "and avoid ASCII \" inside strings."
    )
    return [
        {"role": "system", "content": system_prompt()},
        {"role": "user", "content": user},
    ]


def claude_model_rejects_sampling(model: str) -> bool:
    """Claude 4.7 and later, and every Claude 5 model, reject sampling fields.

    Sending ``temperature``, ``top_p``, or ``top_k`` returns HTTP 400
    (``temperature is deprecated for this model``). Earlier models still
    accept ``temperature``.
    """
    match = re.search(
        r"claude-(?:sonnet|opus|haiku|fable)-(\d+)(?:-(\d+))?",
        (model or "").strip().casefold(),
    )
    if not match:
        return False
    major = int(match.group(1))
    minor = int(match.group(2) or 0)
    if major >= 5:
        return True
    return major == 4 and minor >= 7


def _anthropic_sampling_fields(config: ChatConfig) -> dict[str, float]:
    if claude_model_rejects_sampling(config.model):
        return {}
    return {"temperature": config.temperature}


def _split_system_messages(
    messages: list[dict[str, str]],
) -> tuple[str | None, list[dict[str, str]]]:
    system_parts: list[str] = []
    chat_messages: list[dict[str, str]] = []
    for message in messages:
        role = message.get("role", "")
        content = message.get("content", "")
        if role == "system":
            if content:
                system_parts.append(content)
            continue
        chat_messages.append({"role": role, "content": content})
    system = "\n\n".join(system_parts) if system_parts else None
    return system, chat_messages


def _openai_chat_completion(
    messages: list[dict[str, str]],
    config: ChatConfig,
    *,
    session: requests.Session,
) -> str:
    url = f"{config.base_url.rstrip('/')}/chat/completions"
    response = session.post(
        url,
        headers={
            "Authorization": f"Bearer {config.api_key}",
            "Content-Type": "application/json",
        },
        json={
            "model": config.model,
            "temperature": config.temperature,
            "messages": messages,
        },
        timeout=config.timeout_seconds,
    )
    if response.status_code >= 400:
        raise RuntimeError(
            f"OpenAI Chat Completions HTTP {response.status_code}: {response.text[:500]}"
        )
    payload = response.json()
    try:
        content = payload["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise RuntimeError(f"Unexpected OpenAI chat response: {payload!r}") from exc
    if not isinstance(content, str):
        raise RuntimeError(f"OpenAI chat response content is not a string: {content!r}")
    return content.strip()


def _anthropic_text_from_content(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if not isinstance(content, list):
        raise RuntimeError(f"Unexpected Anthropic content shape: {content!r}")
    parts: list[str] = []
    for block in content:
        if isinstance(block, dict) and block.get("type") == "text":
            text = block.get("text")
            if isinstance(text, str) and text:
                parts.append(text)
    if not parts:
        raise RuntimeError(f"Anthropic response had no text blocks: {content!r}")
    return "\n".join(parts).strip()


def _anthropic_messages(
    messages: list[dict[str, str]],
    config: ChatConfig,
    *,
    session: requests.Session,
) -> str:
    system, chat_messages = _split_system_messages(messages)
    if not chat_messages:
        raise RuntimeError("Anthropic request requires at least one non-system message")

    url = f"{config.base_url.rstrip('/')}/v1/messages"
    body: dict[str, Any] = {
        "model": config.model,
        "max_tokens": config.max_tokens,
        **_anthropic_sampling_fields(config),
        "messages": chat_messages,
    }
    if system:
        body["system"] = system

    response = session.post(
        url,
        headers={
            "x-api-key": config.api_key,
            "anthropic-version": config.anthropic_version,
            "Content-Type": "application/json",
        },
        json=body,
        timeout=config.timeout_seconds,
    )
    if response.status_code >= 400:
        raise RuntimeError(
            f"Anthropic Messages HTTP {response.status_code}: {response.text[:500]}"
        )
    payload = response.json()
    try:
        content = payload["content"]
    except (KeyError, TypeError) as exc:
        raise RuntimeError(f"Unexpected Anthropic response: {payload!r}") from exc
    return _anthropic_text_from_content(content)


def chat_completion(
    messages: list[dict[str, str]],
    config: ChatConfig,
    *,
    session: requests.Session | None = None,
) -> str:
    http = session or requests.Session()
    if config.provider == "anthropic":
        return _anthropic_messages(messages, config, session=http)
    return _openai_chat_completion(messages, config, session=http)


def _guess_image_media_type(path: Path | None, raw: bytes) -> str:
    # Prefer magic bytes over the filename: share-preview PNGs are often saved
    # (or attached in Airtable) with a .jpg suffix.
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw.startswith(b"RIFF") and b"WEBP" in raw[:16]:
        return "image/webp"
    if raw.startswith(b"GIF87a") or raw.startswith(b"GIF89a"):
        return "image/gif"
    if path is not None:
        guessed, _ = mimetypes.guess_type(str(path))
        if guessed and guessed.startswith("image/"):
            return guessed
    return "image/jpeg"


def chat_completion_with_image(
    prompt: str,
    image_bytes: bytes,
    config: ChatConfig,
    *,
    media_type: str = "image/jpeg",
    session: requests.Session | None = None,
) -> str:
    """Multimodal chat: text prompt + one image."""
    if not image_bytes:
        raise ValueError("image_bytes is required")
    http = session or requests.Session()
    encoded = base64.b64encode(image_bytes).decode("ascii")
    if config.provider == "anthropic":
        messages: list[dict[str, Any]] = [
            {
                "role": "user",
                "content": [
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": media_type,
                            "data": encoded,
                        },
                    },
                    {"type": "text", "text": prompt},
                ],
            }
        ]
        return _anthropic_messages_multimodal(messages, config, session=http)

    messages = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {
                    "type": "image_url",
                    "image_url": {
                        "url": f"data:{media_type};base64,{encoded}",
                    },
                },
            ],
        }
    ]
    return _openai_chat_completion_multimodal(messages, config, session=http)


def _openai_chat_completion_multimodal(
    messages: list[dict[str, Any]],
    config: ChatConfig,
    *,
    session: requests.Session,
) -> str:
    url = f"{config.base_url.rstrip('/')}/chat/completions"
    response = session.post(
        url,
        headers={
            "Authorization": f"Bearer {config.api_key}",
            "Content-Type": "application/json",
        },
        json={
            "model": config.model,
            "temperature": config.temperature,
            "messages": messages,
        },
        timeout=config.timeout_seconds,
    )
    if response.status_code >= 400:
        raise RuntimeError(
            f"OpenAI Chat Completions HTTP {response.status_code}: {response.text[:500]}"
        )
    payload = response.json()
    try:
        content = payload["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise RuntimeError(f"Unexpected OpenAI chat response: {payload!r}") from exc
    if not isinstance(content, str):
        raise RuntimeError(f"OpenAI chat response content is not a string: {content!r}")
    return content.strip()


def _anthropic_messages_multimodal(
    messages: list[dict[str, Any]],
    config: ChatConfig,
    *,
    session: requests.Session,
) -> str:
    url = f"{config.base_url.rstrip('/')}/v1/messages"
    body: dict[str, Any] = {
        "model": config.model,
        "max_tokens": min(config.max_tokens, 1024),
        **_anthropic_sampling_fields(config),
        "messages": messages,
    }
    response = session.post(
        url,
        headers={
            "x-api-key": config.api_key,
            "anthropic-version": config.anthropic_version,
            "Content-Type": "application/json",
        },
        json=body,
        timeout=config.timeout_seconds,
    )
    if response.status_code >= 400:
        raise RuntimeError(
            f"Anthropic Messages HTTP {response.status_code}: {response.text[:500]}"
        )
    payload = response.json()
    try:
        content = payload["content"]
    except (KeyError, TypeError) as exc:
        raise RuntimeError(f"Unexpected Anthropic response: {payload!r}") from exc
    return _anthropic_text_from_content(content)


def _nonempty_string_lines(items: Any) -> list[str]:
    if not isinstance(items, list):
        return []
    return [
        item.strip()
        for item in items
        if isinstance(item, str) and item.strip()
    ]


def _slice_first_json_array(text: str) -> str | None:
    """Return the first top-level ``[...]`` slice, respecting quoted strings."""
    start = text.find("[")
    if start < 0:
        return None
    depth = 0
    in_string = False
    escape = False
    for index, char in enumerate(text[start:], start):
        if in_string:
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "[":
            depth += 1
        elif char == "]":
            depth -= 1
            if depth == 0:
                return text[start : index + 1]
    return None


def _extract_named_json_string_array(text: str, key: str) -> list[str] | None:
    """Leniently take the first JSON string array after ``"key":``."""
    match = re.search(rf'"{re.escape(key)}"\s*:', text)
    if match is None:
        return None
    sliced = _slice_first_json_array(text[match.end() :])
    if sliced is None:
        return None
    return _extract_json_string_array(sliced)


def is_side_series_line(line: str) -> bool:
    """True for a side-edge series label or its episode number.

    These thumbnails put a series name (``Wisdom Bomb``) and a number
    (``09``, ``11``, ``12``) vertically beside the caption. That text stays
    in English on the design and is not part of the translated caption.
    """
    key = re.sub(r"[^0-9A-Za-z]+", " ", line).strip().casefold()
    if not key:
        return False
    if re.fullmatch(r"wisdom bomb(?:\s+\d{1,3})?", key):
        return True
    return re.fullmatch(r"\d{1,3}", key) is not None


def without_side_series_lines(lines: list[str]) -> list[str]:
    return [line for line in lines if not is_side_series_line(line)]


def is_signature_line(line: str) -> bool:
    """True for a standalone Sadhguru signature, not a caption that names him.

    Covers print a cursive Sadhguru mark under the headline. That mark stays
    on the design and is not translated. A question such as ``Sadhguru?`` is
    caption text, as is any longer line (``with Sadhguru``).
    """
    if "?" in line:
        return False
    key = re.sub(r"[^0-9A-Za-z]+", " ", line).strip().casefold()
    return key == "sadhguru"


def without_signature_lines(lines: list[str]) -> list[str]:
    return [line for line in lines if not is_signature_line(line)]


def parse_caption_lines_json(raw: str, *, include_ignored: bool = False) -> list[str]:
    """Parse vision caption extraction output into non-empty caption lines."""
    cleaned = _strip_code_fence(raw)
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        parsed = None
    if isinstance(parsed, dict):
        lines = _nonempty_string_lines(parsed.get("caption"))
        if include_ignored:
            lines.extend(_nonempty_string_lines(parsed.get("ignored")))
        return lines
    if isinstance(parsed, list):
        return _nonempty_string_lines(parsed)
    named = _extract_named_json_string_array(cleaned, "caption")
    if named is not None:
        return [item.strip() for item in named if item.strip()]
    extracted = _extract_json_string_array(cleaned)
    if extracted is not None:
        return [item.strip() for item in extracted if item.strip()]
    # Fallback: plain lines
    return [line.strip() for line in cleaned.splitlines() if line.strip()]


def extract_caption_lines_from_image(
    image_bytes: bytes,
    config: ChatConfig,
    *,
    media_type: str = "image/jpeg",
    session: requests.Session | None = None,
    include_all_overlay: bool = False,
) -> list[str]:
    prompt = (
        CANVA_COVER_EXTRACT_PROMPT if include_all_overlay else CAPTION_EXTRACT_PROMPT
    )
    raw = chat_completion_with_image(
        prompt,
        image_bytes,
        config,
        media_type=media_type,
        session=session,
    )
    lines = parse_caption_lines_json(raw, include_ignored=include_all_overlay)
    return without_signature_lines(without_side_series_lines(lines))


def extract_caption_lines_from_image_path(
    path: Path,
    config: ChatConfig,
    *,
    session: requests.Session | None = None,
    include_all_overlay: bool = False,
) -> list[str]:
    raw = path.read_bytes()
    media_type = _guess_image_media_type(path, raw)
    return extract_caption_lines_from_image(
        raw,
        config,
        media_type=media_type,
        session=session,
        include_all_overlay=include_all_overlay,
    )


def _strip_code_fence(text: str) -> str:
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```(?:json)?\s*", "", stripped)
        stripped = re.sub(r"\s*```$", "", stripped)
    return stripped.strip()


def _repair_llm_json_string_array(text: str) -> str:
    """Fix common LLM mistakes: unescaped \" ending as \"\", before , or ]."""
    # "…?"",  /  "…."",  → close the string with a single "
    return re.sub(r'""(\s*[,]])', r'"\1', text)


def _extract_json_string_array(text: str) -> list[str] | None:
    """
    Lenient scan for a JSON-looking array of strings.

    Treats the end of each element as a quote followed by comma/] (or the
    broken LLM form \"\", / \"\"] ), so internal ASCII quotes from dialogue
    do not have to be escaped.
    """
    cleaned = text.strip()
    start = cleaned.find("[")
    end = cleaned.rfind("]")
    if start < 0 or end <= start:
        return None
    body = cleaned[start + 1 : end]
    items: list[str] = []
    i = 0
    n = len(body)
    while i < n:
        while i < n and body[i] in " \t\r\n,":
            i += 1
        if i >= n:
            break
        if body[i] != '"':
            return None
        i += 1
        chunk_start = i
        match = re.search(r'""?\s*(,|$)', body[i:])
        if match is None:
            return None
        chunk = body[chunk_start : i + match.start()]
        # If the model used "", keep content before the extra quote.
        items.append(chunk)
        i = i + match.end()
    return items


def _normalize_batch_translation_list(
    parsed: list[Any],
    expected: int,
) -> list[str]:
    if len(parsed) != expected:
        raise RuntimeError(
            f"Batch translation JSON must be a list of length {expected}, got {parsed!r}"
        )
    out: list[str] = []
    for item in parsed:
        if not isinstance(item, str):
            raise RuntimeError(f"Batch translation item is not a string: {item!r}")
        text = item.strip()
        if not text:
            raise RuntimeError("Batch translation contains an empty string")
        out.append(text)
    return out


def parse_batch_translations(raw: str, expected: int) -> list[str]:
    cleaned = _strip_code_fence(raw)
    candidates = [cleaned, _repair_llm_json_string_array(cleaned)]
    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, list):
            return _normalize_batch_translation_list(parsed, expected)

    extracted = _extract_json_string_array(cleaned)
    if extracted is not None:
        return _normalize_batch_translation_list(extracted, expected)

    # Fallback: one translation per non-empty line (no JSON wrapper).
    lines = [line.strip() for line in cleaned.splitlines() if line.strip()]
    if len(lines) == expected and not lines[0].startswith("["):
        return lines
    raise RuntimeError(
        f"Could not parse batch translations as JSON (expected {expected}): {raw[:300]!r}"
    )


def translate_cue_texts(
    cue_texts: list[str],
    index: RetrievalIndex,
    config: ChatConfig,
    *,
    top_k: int = DEFAULT_TOP_K,
    batch_size: int = DEFAULT_BATCH_SIZE,
    record_type: str | None = None,
    session: requests.Session | None = None,
) -> list[str]:
    if not cue_texts:
        return []
    if batch_size < 1:
        raise ValueError("batch_size must be >= 1")

    http = session or requests.Session()
    translations: list[str] = []
    for start in range(0, len(cue_texts), batch_size):
        batch = cue_texts[start : start + batch_size]
        examples_per_cue = [index.retrieve(text, k=top_k) for text in batch]
        if len(batch) == 1:
            absolute = start
            previous_en = cue_texts[absolute - 1] if absolute > 0 else None
            next_en = (
                cue_texts[absolute + 1] if absolute + 1 < len(cue_texts) else None
            )
            messages = build_single_cue_messages(
                batch[0],
                examples_per_cue[0],
                record_type=record_type,
                previous_en=previous_en,
                next_en=next_en,
            )
            translations.append(chat_completion(messages, config, session=http))
            continue
        messages = build_batch_messages(
            batch,
            examples_per_cue,
            record_type=record_type,
            all_document_cues=cue_texts,
            batch_start=start,
        )
        raw = chat_completion(messages, config, session=http)
        try:
            translations.extend(parse_batch_translations(raw, len(batch)))
        except RuntimeError:
            # Batch JSON still unusable — translate cues one at a time.
            for offset, (cue_en, examples) in enumerate(zip(batch, examples_per_cue)):
                absolute = start + offset
                previous_en = cue_texts[absolute - 1] if absolute > 0 else None
                next_en = (
                    cue_texts[absolute + 1]
                    if absolute + 1 < len(cue_texts)
                    else None
                )
                single_messages = build_single_cue_messages(
                    cue_en,
                    examples,
                    record_type=record_type,
                    previous_en=previous_en,
                    next_en=next_en,
                )
                translations.append(
                    chat_completion(single_messages, config, session=http)
                )
    polished = polish_subtitle_translations(cue_texts, translations)
    return [
        apply_translation_casing(text, record_type) for text in polished
    ]


def translate_cues(
    cues: list[Cue],
    index: RetrievalIndex,
    config: ChatConfig,
    *,
    top_k: int = DEFAULT_TOP_K,
    batch_size: int = DEFAULT_BATCH_SIZE,
    record_type: str | None = None,
    session: requests.Session | None = None,
) -> list[Cue]:
    texts = translate_cue_texts(
        [cue.text for cue in cues],
        index,
        config,
        top_k=top_k,
        batch_size=batch_size,
        record_type=record_type,
        session=session,
    )
    return [
        Cue(index=cue.index, start=cue.start, end=cue.end, text=bg)
        for cue, bg in zip(cues, texts)
    ]


def translate_srt_text(
    source_srt: str,
    index: RetrievalIndex,
    config: ChatConfig,
    *,
    top_k: int = DEFAULT_TOP_K,
    batch_size: int = DEFAULT_BATCH_SIZE,
    record_type: str | None = None,
    session: requests.Session | None = None,
) -> str:
    cues = parse_srt(source_srt)
    translated = translate_cues(
        cues,
        index,
        config,
        top_k=top_k,
        batch_size=batch_size,
        record_type=record_type,
        session=session,
    )
    return write_srt(translated)


def build_metadata_messages(
    en_text: str,
    examples: list[CorpusHit],
    *,
    kind: Literal["title", "description", "caption"],
) -> list[dict[str, str]]:
    name = _target_language_name()
    if kind == "title":
        system = metadata_title_system_prompt()
        field_label = "title"
        instructions = (
            f"Translate the English YouTube title into {name}.\n"
            "Keep it concise and natural for YouTube.\n\n"
        )
    elif kind == "description":
        system = metadata_description_system_prompt()
        field_label = "description"
        instructions = (
            f"Translate the English YouTube description into {name}.\n"
            "Preserve paragraph breaks. Do not invent links or hashtags.\n\n"
        )
    elif kind == "caption":
        system = metadata_caption_system_prompt()
        field_label = "caption"
        instructions = (
            f"Translate the English thumbnail caption into {name}.\n"
            "Keep the same subject. A question about a named person stays about "
            "that person. Address the reader only when the English addresses "
            "the reader. Keep proper names. A name split across rows is still "
            "one name: translate it once. Do not add words or lines just so the "
            "translation has the same number of lines as the English. "
            "Rows \"Experience\" / \"Living\" / \"Mukti\" are "
            "\"Изживейте\" / \"Мукти\". When a source row is translated, keep "
            "that translation on its own line. Rows \"Fermented\" / \"Foods\" "
            "stay \"Ферментирали\" / \"Храни\".\n"
            f"{caption_layout_instructions()}\n"
            "Do not add credits, hashtags, logos, notes, or a second version.\n\n"
        )
    else:
        raise ValueError(f"Unsupported metadata kind: {kind!r}")

    user = (
        f"{instructions}"
        f"Examples from prior Sadhguru translations:\n{format_examples(examples)}\n\n"
        f"English {field_label}:\n{en_text}\n\n"
        f"Respond with {name} {field_label} text only"
        + (
            ", with no notes and no second version."
            if kind == "caption"
            else "."
        )
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]


_LABELED_TRANSLATOR_NOTE_RE = re.compile(
    r"(?im)^(?:note|забележка|correction|корекция)\s*[:：]"
)


def _is_english_commentary(paragraph: str) -> bool:
    """True for an unlabeled English explanation between translation drafts.

    Caption lines and proper names stay. A long Latin sentence that explains
    the translation does not.
    """
    text = paragraph.strip()
    if len(text) < 80:
        return False
    letters = [char for char in text if char.isalpha()]
    if len(letters) < 40:
        return False
    latin = sum(1 for char in letters if "a" <= char.casefold() <= "z")
    cyrillic = sum(1 for char in letters if "\u0400" <= char <= "\u04ff")
    if latin < cyrillic * 2:
        return False
    return bool(re.search(r"[.!?]", text))


def _caption_words(text: str) -> list[str]:
    return _CAPTION_WORD_RE.findall(text or "")


def caption_is_sentence_case(text: str) -> bool:
    """True when only the first word is capitalized and later words are lowercase."""
    words = _caption_words(text)
    if len(words) < 2:
        return False
    for word in words[1:]:
        first = next((char for char in word if char.isalpha()), "")
        if first and first.isupper():
            return False
    return True


def caption_case_rejected(en_text: str, translated: str) -> bool:
    """Reject a sentence-case caption when the English caption is not sentence case."""
    if len(_caption_words(en_text)) < 2 or caption_is_sentence_case(en_text):
        return False
    return caption_is_sentence_case(translated)


def _caption_case_retry_messages(
    messages: list[dict[str, str]],
    translated: str,
) -> list[dict[str, str]]:
    retry = [dict(message) for message in messages]
    if not retry:
        return retry
    retry[-1]["content"] = (
        f"{retry[-1].get('content', '')}\n\n"
        "The previous translation used sentence case:\n"
        f"{translated}\n\n"
        "Translate again. Match the capitalization of the English caption. "
        "Where the English capitalizes a word, capitalize the corresponding word."
    )
    return retry


def strip_translator_notes(text: str) -> str:
    """Keep one translation when the model adds a note and a second draft.

    A response shaped as draft, then a note, then a final version keeps the
    text after the note. A note with nothing after it is dropped. Notes are
    labeled (``Note:``) or an unlabeled English explanation.
    """
    raw = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not raw:
        return ""
    paragraphs = [part.strip() for part in re.split(r"\n\s*\n", raw) if part.strip()]
    before: list[str] = []
    after: list[str] = []
    saw_note = False
    for paragraph in paragraphs:
        if _LABELED_TRANSLATOR_NOTE_RE.match(paragraph) or _is_english_commentary(
            paragraph
        ):
            saw_note = True
            continue
        if saw_note:
            after.append(paragraph)
        else:
            before.append(paragraph)
    if not saw_note:
        return raw
    chosen = after or before
    return "\n\n".join(chosen).strip()


def translate_metadata_field(
    en_text: str,
    *,
    kind: Literal["title", "description", "caption"],
    index: RetrievalIndex,
    config: ChatConfig,
    top_k: int = DEFAULT_METADATA_TOP_K,
    session: requests.Session | None = None,
) -> str:
    text = (en_text or "").strip()
    if not text:
        raise ValueError(f"Cannot translate empty metadata {kind}")

    examples = index.retrieve(text, k=top_k)
    messages = build_metadata_messages(text, examples, kind=kind)
    field_config = config
    if kind == "title" and config.max_tokens > DEFAULT_METADATA_TITLE_MAX_TOKENS:
        field_config = ChatConfig(
            api_key=config.api_key,
            provider=config.provider,
            base_url=config.base_url,
            model=config.model,
            temperature=config.temperature,
            max_tokens=DEFAULT_METADATA_TITLE_MAX_TOKENS,
            timeout_seconds=config.timeout_seconds,
            anthropic_version=config.anthropic_version,
            caption_model=config.caption_model,
            caption_max_tokens=config.caption_max_tokens,
        )
    elif kind == "caption":
        caption_model = config.caption_model or (
            CAPTION_ANTHROPIC_MODEL
            if config.provider == "anthropic"
            else config.model
        )
        caption_max_tokens = (
            config.caption_max_tokens or DEFAULT_METADATA_CAPTION_MAX_TOKENS
        )
        if caption_model != config.model or caption_max_tokens != config.max_tokens:
            field_config = ChatConfig(
                api_key=config.api_key,
                provider=config.provider,
                base_url=config.base_url,
                model=caption_model,
                temperature=config.temperature,
                max_tokens=caption_max_tokens,
                timeout_seconds=config.timeout_seconds,
                anthropic_version=config.anthropic_version,
                caption_model=caption_model,
                caption_max_tokens=caption_max_tokens,
            )

    attempts = CAPTION_CASE_ATTEMPTS if kind == "caption" else 1
    translated = ""
    request_messages = messages
    for attempt in range(attempts):
        translated = strip_translator_notes(
            chat_completion(request_messages, field_config, session=session)
        )
        if not translated:
            raise RuntimeError(f"Empty {kind} translation returned by model")
        if kind != "caption" or not caption_case_rejected(text, translated):
            return translated
        if attempt + 1 < attempts:
            request_messages = _caption_case_retry_messages(messages, translated)
    return translated


def token_jaccard(a: str, b: str) -> float:
    left = set(re.findall(r"\w+", a.casefold(), flags=re.UNICODE))
    right = set(re.findall(r"\w+", b.casefold(), flags=re.UNICODE))
    if not left and not right:
        return 1.0
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


def compare_srt_pair(human_srt: str, ai_srt: str) -> dict[str, Any]:
    human = parse_srt(human_srt)
    ai = parse_srt(ai_srt)
    n = min(len(human), len(ai))
    rows: list[dict[str, Any]] = []
    overlaps: list[float] = []
    for index in range(n):
        overlap = token_jaccard(human[index].text, ai[index].text)
        overlaps.append(overlap)
        rows.append(
            {
                "cue_index": human[index].index,
                "start": human[index].start,
                "end": human[index].end,
                "en": "",  # filled by caller when available
                "human_bg": human[index].text,
                "ai_bg": ai[index].text,
                "token_jaccard": round(overlap, 4),
            }
        )
    mean_overlap = sum(overlaps) / len(overlaps) if overlaps else 0.0
    return {
        "human_cues": len(human),
        "ai_cues": len(ai),
        "compared_cues": n,
        "mean_token_jaccard": round(mean_overlap, 4),
        "rows": rows,
    }
