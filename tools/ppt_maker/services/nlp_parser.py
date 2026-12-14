"""Lightweight zero-token NLP pre-parser for PPT prompts."""

from __future__ import annotations

import re
from typing import Optional
from tools.ppt_maker.schemas.ppt_schemas import PPTGenerationRequest

_SLIDE_COUNT_RE = re.compile(r"\b(\d{1,2})\s*[-\s]?\s*(?:slides?|pages?)\b", re.IGNORECASE)
_RATIO_16_9_RE = re.compile(r"\b(?:16\s*[:x]\s*9|widescreen)\b", re.IGNORECASE)
_RATIO_4_3_RE = re.compile(r"\b(?:4\s*[:x]\s*3|standard\s+ratio)\b", re.IGNORECASE)
_RATIO_9_16_RE = re.compile(r"\b(?:9\s*[:x]\s*16|vertical|portrait)\b", re.IGNORECASE)


def _is_auto(value: Optional[str]) -> bool:
    return not value or value.strip().lower() in {"", "auto", "default", "none"}


def apply_nlp_defaults(request: PPTGenerationRequest) -> PPTGenerationRequest:
    """
    Extract slides count, theme, design style, aspect ratio, and presentation type
    from the user's prompt when optional fields are left on Auto, saving LLM tokens.
    """
    combined = f"{request.topic} {request.description}".strip()
    lower = combined.lower()

    # 1. Slides count
    slides = request.number_of_slides
    if slides is None or slides <= 0:
        match = _SLIDE_COUNT_RE.search(combined)
        if match:
            parsed_count = int(match.group(1))
            slides = max(3, min(20, parsed_count))
        else:
            slides = 6

    # 2. Theme
    theme = request.design_theme
    if _is_auto(theme):
        if any(k in lower for k in ["light", "white", "bright", "clean light"]):
            theme = "Minimal Light"
        elif any(k in lower for k in ["slate", "minimal", "grey", "gray", "monochrome"]):
            theme = "Minimalist Slate"
        elif any(k in lower for k in ["purple", "violet", "amethyst", "royal", "luxury"]):
            theme = "Royal Amethyst"
        elif any(k in lower for k in ["green", "emerald", "eco", "nature", "finance", "growth"]):
            theme = "Emerald Growth"
        elif any(k in lower for k in ["sunset", "orange", "pink", "warm", "festive", "coral"]):
            theme = "Sunset Glow"
        else:
            theme = "Deep Midnight"

    # 3. Aspect ratio
    ratio = request.aspect_ratio
    if _is_auto(ratio):
        if _RATIO_4_3_RE.search(combined):
            ratio = "4:3 Standard"
        elif _RATIO_9_16_RE.search(combined):
            ratio = "9:16 Vertical"
        else:
            ratio = "16:9 Widescreen"

    # 4. Design / layout style
    layout_style = request.layout_style
    if _is_auto(layout_style):
        if any(k in lower for k in ["minimal", "clean", "simple"]):
            layout_style = "Minimalist Clean"
        elif any(k in lower for k in ["corporate", "executive", "formal", "board"]):
            layout_style = "Executive Corporate"
        elif any(k in lower for k in ["bold", "vibrant", "creative", "modern"]):
            layout_style = "Bold Creative"
        else:
            layout_style = "Modern Gradient"

    # 5. Presentation type
    pres_type = request.presentation_type
    if _is_auto(pres_type) or pres_type == "Business Presentation":
        if any(k in lower for k in ["pitch", "investor", "startup", "fundraising"]):
            pres_type = "Pitch Deck"
        elif any(k in lower for k in ["marketing", "campaign", "social", "brand"]):
            pres_type = "Marketing Strategy"
        elif any(k in lower for k in ["sales", "product", "demo", "offer"]):
            pres_type = "Business Sales"
        elif any(k in lower for k in ["workshop", "training", "course", "tutorial", "education"]):
            pres_type = "Training & Workshop"
        elif any(k in lower for k in ["report", "quarterly", "q1", "q2", "q3", "q4", "financial"]):
            pres_type = "Quarterly Report"
        else:
            pres_type = "Business Presentation"

    # Keep topic concise (max 200 chars) and put full prompt in description if longer
    clean_topic = request.topic.strip()
    description = request.description.strip()
    if len(clean_topic) > 120 and not description:
        description = clean_topic
        clean_topic = clean_topic[:120].rsplit(" ", 1)[0].strip()

    return request.model_copy(
        update={
            "topic": clean_topic,
            "description": description,
            "number_of_slides": slides,
            "design_theme": theme,
            "aspect_ratio": ratio,
            "layout_style": layout_style,
            "presentation_type": pres_type,
        }
    )
