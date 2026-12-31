"""Topic-aware structured fallback generator when live LLM credits or keys are unavailable."""

from __future__ import annotations

import re
from typing import Any, Dict, List

from tools.ppt_maker.schemas.ppt_schemas import PPTGenerationRequest


def _clean_topic_title(raw_topic: str) -> str:
    cleaned = re.sub(
        r"^(?:create|make|generate|build|design)\s+(?:an?\s+)?(?:\d{1,2}[-\s]?slides?\s+)?(?:presentation|ppt|deck|slides?)\s+(?:on|about|for)\s+",
        "",
        (raw_topic or "").strip(),
        flags=re.IGNORECASE,
    ).strip()
    return (cleaned[:90].rstrip(" ,.;:") or raw_topic.strip()[:90] or "Presentation")


def _split_focus_points(request: PPTGenerationRequest) -> List[str]:
    points = [p.strip() for p in request.key_focus_points.split(",") if p.strip()]
    if points:
        return points
    return [
        "Market Opportunity",
        "Core Challenges",
        "Solution Architecture",
        "Growth Metrics",
        "Execution Roadmap",
        "Strategic Advantages",
    ]


def build_fallback_context(request: PPTGenerationRequest) -> Dict[str, Any]:
    """Build a structured, input-tailored deck context dictionary for validation and PPTX export."""
    focus_points = _split_focus_points(request)
    brand = request.brand_name or "Strategic"
    topic_title = _clean_topic_title(request.topic)
    total = request.number_of_slides
    slides: List[Dict[str, Any]] = []

    # Slide 1: Cover
    slides.append(
        {
            "layout": "title",
            "title": topic_title,
            "subtitle": f"{request.presentation_type} for {request.target_audience} ({request.category})",
            "speaker_notes": f"Welcome {request.target_audience} to this {request.tone.lower()} overview of {topic_title}.",
        }
    )

    middle_slots = total - (2 if request.include_cta else 1)
    candidate_blocks: List[Dict[str, Any]] = [
        {
            "layout": "stats",
            "title": f"{topic_title}: Key Opportunity Metrics",
            "subtitle": f"Benchmarks aligned for {request.target_audience}",
            "stats": [
                {"label": "Target Impact", "value": "3.2x", "detail": "Projected efficiency uplift"},
                {"label": "Adoption Focus", "value": "85%", "detail": f"Key {request.category} priority"},
                {"label": "Time Saved", "value": "60%", "detail": "Faster execution cycle"},
            ],
            "bullets": [
                f"Focus area: {focus_points[0]} drives measurable {request.category.lower()} outcomes.",
                request.description[:120] if request.description else f"Built for {request.target_audience} with {request.tone.lower()} clarity.",
            ],
            "speaker_notes": f"Highlight the headline metrics for {request.topic}.",
        },
        {
            "layout": "two_column",
            "title": f"{focus_points[0]} vs. Execution Strategy",
            "subtitle": f"Bridging current gaps in {request.category}",
            "left_heading": "Current Challenges",
            "left_points": [
                f"Fragmented workflows slowing down {request.topic}",
                f"Limited visibility for {request.target_audience}",
                "Manual processes increasing turnaround cost",
            ],
            "right_heading": f"{brand} Approach",
            "right_points": [
                f"Structured focus on {focus_points[0]}",
                "Validated data-backed decision workflows",
                f"Consistent {request.tone.lower()} execution across teams",
            ],
            "speaker_notes": "Contrast existing bottlenecks against the proposed framework.",
        },
    ]

    if request.include_charts:
        candidate_blocks.append(
            {
                "layout": "chart",
                "title": f"{request.topic} Performance Trajectory",
                "subtitle": "Quarterly impact projection across core initiatives",
                "chart": {
                    "title": "Projected Growth Index",
                    "chart_type": "column",
                    "categories": ["Q1", "Q2", "Q3", "Q4"],
                    "series": [
                        {"name": "With Strategy", "values": [100, 145, 210, 295]},
                        {"name": "Baseline", "values": [90, 102, 115, 128]},
                    ],
                },
                "bullets": [
                    f"Accelerates {focus_points[min(1, len(focus_points) - 1)]} adoption across Q1-Q4.",
                    "Compounding gains driven by standardized workflows.",
                ],
                "speaker_notes": "Walk through quarterly trajectory and expected inflection in Q3-Q4.",
            }
        )

    if request.include_tables:
        candidate_blocks.append(
            {
                "layout": "table",
                "title": f"{request.category} Execution Matrix",
                "subtitle": f"Prioritized pillars for {request.target_audience}",
                "table": {
                    "headers": ["Focus Area", "Owner", "Impact", "Priority"],
                    "rows": [
                        [focus_points[0][:40], brand, "High ROI", "P1"],
                        [focus_points[min(1, len(focus_points) - 1)][:40], "Growth Team", "Scale", "P1"],
                        [focus_points[min(2, len(focus_points) - 1)][:40], "Operations", "Efficiency", "P2"],
                    ],
                },
                "speaker_notes": "Review priority tiers and ownership across workstreams.",
            }
        )

    candidate_blocks.append(
        {
            "layout": "timeline",
            "title": f"{request.topic}: Phased Rollout Roadmap",
            "subtitle": "90-day implementation plan from kickoff to scale",
            "timeline": [
                {"phase": "Phase 1", "title": "Discovery & Setup", "description": f"Align goals for {focus_points[0]}"},
                {"phase": "Phase 2", "title": "Pilot Execution", "description": f"Deploy workflows for {request.target_audience}"},
                {"phase": "Phase 3", "title": "Optimization & Scale", "description": "Measure KPIs and expand adoption"},
            ],
            "speaker_notes": "Outline clear phase gates and accountability milestones.",
        }
    )

    for idx in range(middle_slots):
        if idx < len(candidate_blocks):
            slides.append(candidate_blocks[idx])
        else:
            fp = focus_points[idx % len(focus_points)]
            slides.append(
                {
                    "layout": "bullets",
                    "title": f"Deep Dive: {fp}",
                    "subtitle": f"Practical execution for {request.topic}",
                    "bullets": [
                        f"Prioritize {fp.lower()} with clear success metrics",
                        f"Tailor deliverables for {request.target_audience}",
                        f"Leverage {brand} insights to sustain momentum",
                    ],
                    "speaker_notes": f"Discuss actionable recommendations around {fp}.",
                }
            )

    if request.include_cta:
        slides.append(
            {
                "layout": "cta",
                "title": f"Next Steps with {brand}",
                "subtitle": request.cta_text or f"Get started with {request.topic}",
                "bullets": [
                    request.cta_text or f"Schedule a session to launch {request.topic}",
                    f"Align {request.target_audience} stakeholders on Phase 1",
                ],
                "speaker_notes": "Conclude with next steps and invite questions.",
            }
        )

    return {
        "deck_title": topic_title,
        "deck_subtitle": f"{request.presentation_type} for {request.target_audience}",
        "summary": request.description or f"{total}-slide {request.tone.lower()} presentation on {topic_title}.",
        "slides": slides,
    }
