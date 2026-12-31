"""LLM context generator for structured presentation slide decks."""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Tuple

try:
    from json_repair import repair_json
except ImportError:  # pragma: no cover - fallback if json-repair is not yet installed
    def repair_json(json_str: str, return_objects: bool = False, *args: Any, **kwargs: Any) -> Any:
        if return_objects:
            try:
                return json.loads(json_str)
            except Exception:
                return {}
        return json_str

from tools.ppt_maker.core.config import ToolsSettings, get_settings
from tools.ppt_maker.schemas.ppt_schemas import PPTGenerationRequest
from tools.ppt_maker.services.cache_service import PPTCacheService
from tools.ppt_maker.services.fallback_service import build_fallback_context
from tools.ppt_maker.services.nlp_parser import PPT_TYPE_BLUEPRINTS

logger = logging.getLogger(__name__)


class LLMGenerationError(RuntimeError):
    """Raised when no LLM provider can produce a valid structured deck payload."""


SYSTEM_PROMPT = """You are a Principal Presentation Architect and Visual Storyteller (McKinsey / Apple Keynote standard).
Output ONLY a single valid JSON object. No markdown fences, no commentary, no trailing text.

=== 1. TOP-LEVEL JSON CONTRACT ===
{
  "deck_title": "Short, compelling deck title (3-8 words; never copy raw prompt instructions)",
  "deck_subtitle": "Sharp 1-line value proposition or theme (6-14 words)",
  "summary": "2-sentence executive summary of the presentation",
  "slides": [ ...JSON array of EXACTLY N slide objects with integer "slide_number": 1..N... ]
}

=== 2. STORY ARC & LAYOUT VARIETY ===
- Slide 1: MUST use layout "title" (Cover).
- Middle Slides (2 .. N-1): Build a logical narrative arc (Context/Why Now -> Core Concept/Solution -> Proof/Metrics -> Comparison -> Roadmap/Action).
  - Never repeat the same layout twice in a row unless unavoidable.
  - Prefer clean visual "bullets", "two_column", "stats", and "timeline" slides. Use "chart" or "table" ONLY when real numbers or comparisons genuinely fit the topic.
- Slide N: MUST use layout "cta" (Action CTA for business/sales/launch decks; Key Takeaways / Q&A for education/training/research decks).

=== 3. SLIDE SCHEMA BY LAYOUT ===
Every slide MUST include: "slide_number" (int), "layout", "title", "subtitle", "speaker_notes".
1. "title":
   - title (4-9 words), subtitle (6-14 words), image_query
2. "bullets":
   - title (insight headline, max 10 words), subtitle (max 14 words), bullets (3-5 crisp, scannable items of 8-15 words), image_query
3. "two_column":
   - title, subtitle, left_heading (2-4 words), left_points (3-4 strings), right_heading (2-4 words), right_points (3-4 strings)
4. "stats":
   - title, subtitle, stats (3-4 items of {"label", "value", "detail"} where "value" is short like "99.2%", "7 Days", "3.2x"), bullets (0-2 short takeaways)
5. "chart":
   - title, subtitle, chart: {"title", "chart_type": "column"|"bar"|"line"|"pie", "categories": [3-6 short labels], "series": [{"name", "values": [pure floats/ints matching categories length]}]}, bullets (2-3 crisp insights)
6. "table":
   - title, subtitle, table: {"headers": [3-4 short column names], "rows": [[cell strings matching headers length], 3-5 rows]}
7. "timeline":
   - title, subtitle, timeline (3-4 items of {"phase": "Phase 1"|"Q1"|"Week 1", "title": (2-5 words), "description": (6-14 words)})
8. "cta":
   - title: Engaging closing headline (NEVER copy the CTA button label verbatim into "title"),
   - subtitle: Short supporting line,
   - bullets: (2-3 concrete next steps or key takeaways),
   - image_query

=== 4. COPYWRITING & VISUAL RULES ===
- Action Titles: Write insight-driven headlines (e.g., "Battery Lasts 7 Days vs. 1-Day Smartwatches"), NEVER generic labels ("Introduction", "Overview", "Conclusion").
- Zero Raw Prompt Leakage: Never paste "Create a 7-slide..." into titles or bullets.
- Zero Brand Leakage: Never mention "DhandaGrow" or "Book a demo" unless explicitly requested by the user.
- Clean "image_query" (on "title", "bullets", "cta"): Describe ONE single-subject editorial photograph or sleek 3D product render matching the slide topic and tone. Explicitly avoid collages, grids, split-screens, UI mockups, text, or labels.
- Speaker Notes: Write natural, presenter-ready 1-2 sentence talking points (not a copy of bullets)."""


def build_user_prompt(request: PPTGenerationRequest) -> str:
    """Build a detailed user prompt from validated frontend form inputs."""
    density_guidance = {
        "Concise": "Keep bullets ultra-crisp (max 3-4 bullets per slide, under 12 words each).",
        "Balanced": "Keep bullets scannable (4 bullets per slide, 10-16 words each).",
        "Detailed": "Include richer analytical points (4-5 bullets per slide, up to 22 words each).",
        "In-Depth": "Include richer analytical points (4-5 bullets per slide, up to 22 words each).",
    }.get(request.content_density, "Keep bullets scannable and executive-ready.")

    chart_rule = (
        'Use layout "chart" ONLY if the topic genuinely involves quantitative trends, metrics, or growth data (or if the user asked for a chart). Do NOT force a fake chart for conceptual or storytelling topics.'
        if request.include_charts
        else 'Do NOT use layout "chart".'
    )
    table_rule = (
        'Use layout "table" ONLY if a structured comparison or matrix genuinely adds clarity (or if the user asked for a table). Otherwise prefer clean visual "bullets", "two_column", or "timeline" slides.'
        if request.include_tables
        else 'Do NOT use layout "table".'
    )
    blueprint = PPT_TYPE_BLUEPRINTS.get(request.presentation_type, PPT_TYPE_BLUEPRINTS["Professional / Corporate"])
    closing_label = request.cta_text or blueprint["closing_cta"]
    cta_rule = (
        f'The final slide (slide {request.number_of_slides}) MUST use layout "cta" with an engaging closing "title" (distinct from "{closing_label}") that leads into the action "{closing_label}".'
        if request.include_cta
        else f'The final slide (slide {request.number_of_slides}) MUST be a strong summary/key takeaways slide using layout "cta" with a clear closing "title" and crisp takeaway bullets.'
    )
    notes_rule = (
        "Provide practical 1-2 sentence speaker_notes for every slide."
        if request.include_speaker_notes
        else 'Set "speaker_notes" to "" on every slide.'
    )

    return f"""Create a {request.number_of_slides}-slide {request.presentation_type} presentation in {request.language}.

Input Specification:
- Topic: {request.topic}
- Presentation Type: {request.presentation_type}
- Blueprint Guidance: {blueprint["guide"]}
- Category / Domain: {request.category}
- Target Audience: {request.target_audience}
- Tone: {request.tone}
- Content Density: {request.content_density} ({density_guidance})
- Brand Name: {request.brand_name or "None"}
- Additional Description: {request.description or "None provided"}
- Key Focus Points: {request.key_focus_points or "Tailor slide sections naturally to the topic and presentation type"}

Structural Rules:
- Return JSON with top-level keys: "deck_title", "deck_subtitle", "summary", "slides".
- "slides" MUST be a JSON array ([...]) of EXACTLY {request.number_of_slides} slide objects, each containing an integer "slide_number" from 1 to {request.number_of_slides}. Never return "slides" as a numbered object/dictionary.
- Slide 1 MUST use layout "title" with a vivid, text-free "image_query" describing a relevant hero illustration/photograph.
- {cta_rule}
- {chart_rule}
- {table_rule}
- {notes_rule}
- Provide a clean, topic-accurate "image_query" (no text/letters in the image) for every "title" and "bullets" slide so our renderer embeds crisp visuals.
- Also include varied layouts such as "stats", "two_column", "timeline", and "bullets" where appropriate.
- All chart series values MUST be numbers (int or float), never strings with % or currency symbols.
- All table rows MUST have the exact same column count as table.headers."""


def parse_llm_json(raw_text: str) -> Dict[str, Any]:
    """Parse strict or slightly malformed JSON emitted by an LLM."""
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()

    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        parsed = repair_json(cleaned, return_objects=True)

    if not isinstance(parsed, dict):
        raise LLMGenerationError("LLM response did not decode into a JSON object.")
    # Unwrap if wrapped in a single top-level container like {"presentation": {...}}
    if "slides" not in parsed:
        for key in ("presentation", "deck", "data"):
            nested = parsed.get(key)
            if isinstance(nested, dict) and isinstance(nested.get("slides"), list):
                parsed = nested
                break
    slides = parsed.get("slides")
    if isinstance(slides, dict):
        # Some LLMs return {"1": {...}, "2": {...}} instead of a JSON array
        def _sort_key(item: tuple[Any, Any]) -> tuple[int, str]:
            k = str(item[0]).strip()
            return (0, f"{int(k):06d}") if k.isdigit() else (1, k)

        normalized: List[Dict[str, Any]] = []
        for idx, (k, val) in enumerate(sorted(slides.items(), key=_sort_key), start=1):
            if isinstance(val, dict):
                slide_obj = dict(val)
                if "slide_number" not in slide_obj:
                    slide_obj["slide_number"] = int(k) if str(k).strip().isdigit() else idx
                normalized.append(slide_obj)
        slides = normalized
        parsed["slides"] = slides

    if not isinstance(slides, list) or len(slides) == 0:
        raise LLMGenerationError("LLM response did not contain a non-empty 'slides' list.")
    return parsed


class LLMContextService:
    """Generates structured presentation slide contexts using OpenAI, Groq, or fallback."""

    def __init__(
        self,
        settings: ToolsSettings | None = None,
        cache_service: PPTCacheService | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.cache_service = cache_service or PPTCacheService()

    def _auto_provider_order(self) -> List[str]:
        # Strictly OpenAI-only per product decision
        return ["openai"]

    async def generate_context(
        self, request: PPTGenerationRequest
    ) -> Tuple[Dict[str, Any], str, str, str | None]:
        """Return `(raw_context_dict, provider_name, model_name, optional_notice)`."""
        # 1. Check MongoDB context cache first ($0 cost on repeat/theme-switched decks)
        cached = await self.cache_service.get_cached_context(request)
        if cached is not None:
            cached_ctx, cached_model = cached
            return cached_ctx, "openai-cache", cached_model, None

        user_prompt = build_user_prompt(request)
        errors: List[str] = []

        provider_order = (
            [request.llm_provider]
            if request.llm_provider in {"openai", "groq"}
            else self._auto_provider_order()
        )

        for provider_name in provider_order:
            key = self._resolve_key(provider_name, request)
            if not key:
                continue
            try:
                if provider_name == "openai":
                    raw_text = await self._call_openai(user_prompt, key)
                    parsed = parse_llm_json(raw_text)
                    await self.cache_service.save_cached_context(
                        request, parsed, self.settings.openai_text_model
                    )
                    return parsed, "openai", self.settings.openai_text_model, None
                raw_text = await self._call_groq(user_prompt, key)
                return parse_llm_json(raw_text), "groq", self.settings.groq_model, None
            except Exception as exc:
                logger.warning("%s PPT generation failed: %s", provider_name, exc)
                errors.append(f"{provider_name}: {exc}")

        reason = (
            " | ".join(errors)
            if errors
            else "No LLM API key configured (OPENAI_API_KEY / GROQ_API_KEY)."
        )
        if request.fallback_on_llm_error:
            notice = (
                f"Live LLM unavailable ({reason}). "
                "Generated using structured topic-aware fallback so you can test validation, preview, and .pptx download."
            )
            return build_fallback_context(request), "fallback-template", "deterministic-v1", notice

        raise LLMGenerationError(reason)

    def _resolve_key(self, provider_name: str, request: PPTGenerationRequest) -> str | None:
        if request.api_key_override and (
            request.llm_provider == provider_name or request.llm_provider == "auto"
        ):
            return request.api_key_override.strip() or None
        if provider_name == "openai":
            return self.settings.openai_api_key
        return self.settings.groq_api_key

    async def _call_openai(self, user_prompt: str, api_key: str) -> str:
        from openai import AsyncOpenAI

        client = AsyncOpenAI(
            api_key=api_key,
            timeout=self.settings.request_timeout_seconds,
        )
        completion = await client.chat.completions.create(
            model=self.settings.openai_text_model,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            temperature=0.4,
            max_tokens=4096,
            response_format={"type": "json_object"},
        )
        content = completion.choices[0].message.content or ""
        if not content.strip():
            raise LLMGenerationError("OpenAI returned an empty response.")
        return content

    async def _call_groq(self, user_prompt: str, api_key: str) -> str:
        from groq import AsyncGroq

        client = AsyncGroq(
            api_key=api_key,
            timeout=self.settings.request_timeout_seconds,
        )
        completion = await client.chat.completions.create(
            model=self.settings.groq_model,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            temperature=0.4,
            max_tokens=4096,
            response_format={"type": "json_object"},
        )
        content = completion.choices[0].message.content or ""
        if not content.strip():
            raise LLMGenerationError("Groq returned an empty response.")
        return content
