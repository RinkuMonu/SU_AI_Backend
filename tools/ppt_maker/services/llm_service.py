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
from tools.ppt_maker.services.fallback_service import build_fallback_context

logger = logging.getLogger(__name__)


class LLMGenerationError(RuntimeError):
    """Raised when no LLM provider can produce a valid structured deck payload."""


SYSTEM_PROMPT = """You are an expert presentation strategist and executive slide architect.
Your job is to output STRICT JSON representing a complete, well-structured presentation deck.
Do NOT wrap the JSON in markdown fences or commentary. Output a single JSON object only.

Supported slide layouts and their required fields:
1. "title": deck cover slide -> title, subtitle, speaker_notes
2. "stats": KPI/metrics showcase -> title, subtitle, stats (2 to 4 items of {label, value, detail}), bullets (0-2 takeaways), speaker_notes
3. "two_column": side-by-side comparison -> title, subtitle, left_heading, left_points (2-4 strings), right_heading, right_points (2-4 strings), speaker_notes
4. "chart": data chart + insights -> title, subtitle, chart ({title, chart_type: "column"|"bar"|"line"|"pie", categories: [3-6 labels], series: [{name, values: [numeric floats matching categories length]}]}), bullets (2-3 key insights), speaker_notes
5. "table": structured comparison/matrix -> title, subtitle, table ({headers: [2-4 strings], rows: [[cell strings matching headers length], 2-5 rows]}), speaker_notes
6. "timeline": phased roadmap -> title, subtitle, timeline (3-4 items of {phase, title, description}), speaker_notes
7. "bullets": structured key points -> title, subtitle, bullets (3-5 concise points), speaker_notes
8. "cta": closing call-to-action -> title, subtitle, bullets (2-3 next steps), speaker_notes

Always diversify layouts across middle slides and match the requested slide count, language, tone, and density exactly."""


def build_user_prompt(request: PPTGenerationRequest) -> str:
    """Build a detailed user prompt from validated frontend form inputs."""
    density_guidance = {
        "Concise": "Keep bullets ultra-crisp (max 3-4 bullets per slide, under 12 words each).",
        "Balanced": "Keep bullets scannable (4 bullets per slide, 10-16 words each).",
        "Detailed": "Include richer analytical points (4-5 bullets per slide, up to 22 words each).",
        "In-Depth": "Include richer analytical points (4-5 bullets per slide, up to 22 words each).",
    }.get(request.content_density, "Keep bullets scannable and executive-ready.")

    chart_rule = (
        'Include at least 1 slide with layout "chart" and realistic numeric chart data.'
        if request.include_charts
        else 'Do NOT use layout "chart".'
    )
    table_rule = (
        'Include at least 1 slide with layout "table" and clean comparison rows.'
        if request.include_tables
        else 'Do NOT use layout "table".'
    )
    cta_rule = (
        f'The final slide (slide {request.number_of_slides}) MUST use layout "cta" featuring "{request.cta_text}".'
        if request.include_cta
        else f'The final slide (slide {request.number_of_slides}) should be a strong summary/takeaway slide.'
    )
    notes_rule = (
        "Provide practical 1-2 sentence speaker_notes for every slide."
        if request.include_speaker_notes
        else 'Set "speaker_notes" to "" on every slide.'
    )

    return f"""Create a {request.number_of_slides}-slide presentation in {request.language}.

Input Specification:
- Topic: {request.topic}
- Presentation Type: {request.presentation_type}
- Category / Industry: {request.category}
- Target Audience: {request.target_audience}
- Tone: {request.tone}
- Content Density: {request.content_density} ({density_guidance})
- Brand Name: {request.brand_name or "DhandaGrow AI"}
- Additional Description: {request.description or "None provided"}
- Key Focus Points: {request.key_focus_points or "Cover problem, solution, value proposition, metrics, and execution roadmap"}

Structural Rules:
- Return JSON with top-level keys: "deck_title", "deck_subtitle", "summary", "slides".
- "slides" MUST contain EXACTLY {request.number_of_slides} objects numbered 1 through {request.number_of_slides}.
- Slide 1 MUST use layout "title".
- {cta_rule}
- {chart_rule}
- {table_rule}
- {notes_rule}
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
    if not isinstance(slides, list) or len(slides) == 0:
        raise LLMGenerationError("LLM response did not contain a non-empty 'slides' list.")
    return parsed


class LLMContextService:
    """Generates structured presentation slide contexts using OpenAI, Groq, or fallback."""

    def __init__(self, settings: ToolsSettings | None = None) -> None:
        self.settings = settings or get_settings()

    def _auto_provider_order(self) -> List[str]:
        preferred = (self.settings.ai_provider or "openai").strip().lower()
        if preferred == "groq":
            return ["groq", "openai"]
        return ["openai", "groq"]

    async def generate_context(
        self, request: PPTGenerationRequest
    ) -> Tuple[Dict[str, Any], str, str, str | None]:
        """Return `(raw_context_dict, provider_name, model_name, optional_notice)`."""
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
                    return parse_llm_json(raw_text), "openai", self.settings.openai_text_model, None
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
