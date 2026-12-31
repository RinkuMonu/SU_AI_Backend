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


PPT_TYPE_BLUEPRINTS = {
    "Professional / Corporate": {
        "category": "Business",
        "tone": "Executive & Formal",
        "theme": "Deep Midnight",
        "layout_style": "Executive Corporate",
        "font_style": "Modern Sans",
        "audience": "Executives & Stakeholders",
        "closing_cta": "Key Decisions & Next Steps",
        "include_cta": True,
        "include_charts": True,
        "include_tables": True,
        "guide": "Structure like a McKinsey/executive deck: Executive Summary, Situation/Challenge, Key Drivers, Metrics/Chart, Comparison Table, Strategic Roadmap, and Next Steps.",
    },
    "Education / Academic": {
        "category": "Education",
        "tone": "Clear & Educational",
        "theme": "Minimal Light",
        "layout_style": "Minimalist Clean",
        "font_style": "Executive Serif",
        "audience": "Students & Learners",
        "closing_cta": "Key Takeaways & Q&A",
        "include_cta": False,
        "include_charts": False,
        "include_tables": True,
        "guide": "Structure like an engaging classroom deck: Title, Learning Objectives, Core Concept Breakdown, Real-World Examples, Side-by-Side Comparison, Summary Table, and Key Takeaways / Revision Quiz.",
    },
    "Startup Pitch Deck": {
        "category": "Business",
        "tone": "Confident & Persuasive",
        "theme": "Royal Amethyst",
        "layout_style": "Modern Gradient",
        "font_style": "Modern Sans",
        "audience": "Investors & Founders",
        "closing_cta": "Let's Build Together — Contact Us",
        "include_cta": True,
        "include_charts": True,
        "include_tables": False,
        "guide": "Structure like a YC/investor pitch deck: Cover, Problem, Solution, Market Opportunity (Chart), Product/Value Prop, Traction & KPIs (Stats), Business Model, Roadmap, and The Ask / CTA.",
    },
    "Sales & Marketing": {
        "category": "Marketing",
        "tone": "Persuasive & Energetic",
        "theme": "Sunset Glow",
        "layout_style": "Bold Creative",
        "font_style": "Bold Impact",
        "audience": "Customers & Decision Makers",
        "closing_cta": "Get Started Today",
        "include_cta": True,
        "include_charts": True,
        "include_tables": True,
        "guide": "Structure for high conversion: Attention-grabbing Cover, Customer Pain Points, Unique Solution, Results & Proof (Stats/Chart), Us vs Alternatives (Table), Implementation Steps, and Strong CTA.",
    },
    "Training / Workshop": {
        "category": "Education",
        "tone": "Practical & Encouraging",
        "theme": "Emerald Growth",
        "layout_style": "Minimalist Clean",
        "font_style": "Modern Sans",
        "audience": "Workshop Participants",
        "closing_cta": "Practice Checklist & Q&A",
        "include_cta": False,
        "include_charts": False,
        "include_tables": True,
        "guide": "Structure for hands-on learning: Cover, Agenda & Goals, Core Principles, Do's vs Don'ts (two_column), Step-by-Step Framework (timeline), Quick Reference Table, and Action Checklist.",
    },
    "Product Launch": {
        "category": "Technology",
        "tone": "Bold & Visionary",
        "theme": "Deep Midnight",
        "layout_style": "Modern Gradient",
        "font_style": "Bold Impact",
        "audience": "Users, Press & Partners",
        "closing_cta": "Explore the Launch & Try Now",
        "include_cta": True,
        "include_charts": False,
        "include_tables": True,
        "guide": "Structure like a keynote launch deck: Hero Cover, Why Now, Introducing the Product, Key Features, Performance Stats, Comparison/Pricing Table, Launch Timeline, and CTA.",
    },
    "Research / Case Study": {
        "category": "Business",
        "tone": "Analytical & Objective",
        "theme": "Minimalist Slate",
        "layout_style": "Executive Corporate",
        "font_style": "Executive Serif",
        "audience": "Analysts & Researchers",
        "closing_cta": "Conclusions & Recommendations",
        "include_cta": False,
        "include_charts": True,
        "include_tables": True,
        "guide": "Structure like a structured case study: Cover, Background & Objective, Methodology, Quantitative Findings (Chart), Comparative Data (Table), Key Insights, and Recommendations.",
    },
    "Creative / Portfolio": {
        "category": "Marketing",
        "tone": "Inspiring & Visual",
        "theme": "Sunset Glow",
        "layout_style": "Bold Creative",
        "font_style": "Bold Impact",
        "audience": "Clients & Creative Partners",
        "closing_cta": "Let's Collaborate",
        "include_cta": True,
        "include_charts": False,
        "include_tables": False,
        "guide": "Keep text ultra-punchy and visual-first: Cover, Creative Vision, Signature Work / Concepts, Design Philosophy, Highlights (Stats), Process Timeline, and Collaboration CTA.",
    },
}


def apply_nlp_defaults(request: PPTGenerationRequest) -> PPTGenerationRequest:
    """
    Extract slides count, theme, design style, aspect ratio, and presentation type
    from the user's prompt when optional fields are left on Auto, saving LLM tokens.
    """
    combined = f"{request.topic} {request.description}".strip()
    lower = combined.lower()

    # 1. Presentation type FIRST so blueprint drives smart defaults
    pres_type = request.presentation_type
    if _is_auto(pres_type) or pres_type == "Business Presentation":
        if any(k in lower for k in ["education", "school", "college", "university", "student", "science", "history", "biology", "physics", "lesson", "class", "chapter", "lecture", "study"]):
            pres_type = "Education / Academic"
        elif any(k in lower for k in ["pitch", "investor", "startup", "fundraising"]):
            pres_type = "Startup Pitch Deck"
        elif any(k in lower for k in ["executive", "business review", "corporate", "board deck", "qbr"]):
            pres_type = "Professional / Corporate"
        elif any(k in lower for k in ["marketing", "campaign", "social", "brand", "sales", "offer"]):
            pres_type = "Sales & Marketing"
        elif any(k in lower for k in ["workshop", "training", "course", "tutorial", "bootcamp"]):
            pres_type = "Training / Workshop"
        elif any(k in lower for k in ["launch", "new product", "unveil", "release"]):
            pres_type = "Product Launch"
        elif any(k in lower for k in ["case study", "research", "report", "quarterly", "analysis", "financial"]):
            pres_type = "Research / Case Study"
        elif any(k in lower for k in ["portfolio", "creative", "agency", "showcase"]):
            pres_type = "Creative / Portfolio"
        else:
            pres_type = "Professional / Corporate"

    blueprint = PPT_TYPE_BLUEPRINTS.get(pres_type, PPT_TYPE_BLUEPRINTS["Professional / Corporate"])

    # 2. Slides count
    slides = request.number_of_slides
    if slides is None or slides <= 0:
        match = _SLIDE_COUNT_RE.search(combined)
        if match:
            parsed_count = int(match.group(1))
            slides = max(3, min(20, parsed_count))
        else:
            slides = 7

    # 3. Theme (respect user choice; otherwise whole-word prompt hint -> blueprint default)
    theme = request.design_theme
    if _is_auto(theme):
        if re.search(r"\b(?:light\s+theme|light\s+mode|minimal\s+light|white\s+background|bright\s+theme)\b", lower):
            theme = "Minimal Light"
        elif re.search(r"\b(?:slate|monochrome|grey|gray)\b", lower):
            theme = "Minimalist Slate"
        elif re.search(r"\b(?:purple|violet|amethyst|royal|luxury)\b", lower):
            theme = "Royal Amethyst"
        elif re.search(r"\b(?:emerald|eco|green\s+theme)\b", lower):
            theme = "Emerald Growth"
        elif re.search(r"\b(?:sunset|coral|warm\s+theme|festive)\b", lower):
            theme = "Sunset Glow"
        else:
            theme = blueprint["theme"]

    # 4. Aspect ratio
    ratio = request.aspect_ratio
    if _is_auto(ratio):
        if _RATIO_4_3_RE.search(combined):
            ratio = "4:3 Standard"
        elif _RATIO_9_16_RE.search(combined):
            ratio = "9:16 Vertical"
        else:
            ratio = "16:9 Widescreen"

    # 5. Design / layout style
    layout_style = request.layout_style
    if _is_auto(layout_style):
        if any(k in lower for k in ["minimal", "clean", "simple"]):
            layout_style = "Minimalist Clean"
        elif any(k in lower for k in ["corporate", "executive", "formal", "board"]):
            layout_style = "Executive Corporate"
        elif any(k in lower for k in ["bold", "vibrant", "creative"]):
            layout_style = "Bold Creative"
        else:
            layout_style = blueprint["layout_style"]

    # 6. Category, Tone, Font, Closing CTA
    category = request.category if request.category and request.category != "Business" else blueprint["category"]
    tone = request.tone if request.tone and request.tone != "Professional" else blueprint["tone"]
    font_style = request.font_style if request.font_style and request.font_style != "Modern Sans" else blueprint["font_style"]
    audience = request.target_audience if request.target_audience and request.target_audience != "Professionals" else blueprint["audience"]
    cta_text = request.cta_text.strip() if request.cta_text and request.cta_text.strip() else blueprint["closing_cta"]
    include_cta = blueprint["include_cta"] if not request.cta_text else request.include_cta
    include_charts = blueprint["include_charts"] if request.include_charts else False
    include_tables = blueprint["include_tables"] if request.include_tables else False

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
            "category": category,
            "tone": tone,
            "font_style": font_style,
            "target_audience": audience,
            "cta_text": cta_text,
            "include_cta": include_cta,
            "include_charts": include_charts,
            "include_tables": include_tables,
        }
    )
