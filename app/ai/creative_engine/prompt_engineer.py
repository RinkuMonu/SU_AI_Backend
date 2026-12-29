from typing import Any, Dict, List, Optional

from app.ai.creative_engine.schemas import (
    CreativeAnalysisResult,
    CreativeDirectionPlan,
    EngineeredPrompt,
)

_SFW_GUARD = (
    "strictly safe for work, brand-safe commercial quality, modest and tasteful, "
    "no nudity, no NSFW, no explicit content, no garbled watermarks"
)

_HUMAN_HINTS = (
    "woman", "women", "girl", "girls", "man", "men", "boy", "person", "people",
    "portrait", "face", "model", "family", "founder", "team", "customer",
    "holi", "diwali", "eid", "navratri", "festiv", "saree", "lehenga", "kurta", "ethnic",
)


class PromptEngineer:
    """Stage 5: Deterministic compiler turning analysis + art direction into a clean, hierarchical image prompt."""

    def compile(
        self,
        *,
        analysis: CreativeAnalysisResult,
        direction: CreativeDirectionPlan,
        raw_user_prompt: Optional[str],
        aspect_ratio: str = "1:1",
        use_brand_kit: bool = False,
        brand: Optional[Dict[str, Any]] = None,
        has_reference_images: bool = False,
        ref_count: int = 0,
        refinement_instruction: Optional[str] = None,
    ) -> EngineeredPrompt:
        ar = (aspect_ratio or "1:1").strip()
        orientation_map = {
            "1:1": "square 1:1 balanced composition",
            "4:5": "vertical 4:5 Instagram portrait composition",
            "9:16": "tall vertical 9:16 full-frame story composition",
            "16:9": "widescreen 16:9 landscape composition",
        }
        orientation_desc = orientation_map.get(ar, f"{ar} aspect ratio composition")

        facts = analysis.user_provided
        intent = analysis.intent
        on_img = direction.on_image_copy

        sections: List[str] = []

        # 1. Core visual medium & intent
        sections.append(
            f"Create a scroll-stopping, magazine-grade {direction.visual_medium} designed for {orientation_desc}."
        )

        # 2. Subject / Reference preservation OR original prompt focal subject
        if has_reference_images:
            subj = facts.reference_subject or facts.topic_or_product or "the pinned subject"
            traits = f" ({facts.reference_traits})" if facts.reference_traits else ""
            if ref_count > 1:
                sections.append(
                    f"HERO SUBJECT: Feature ALL {ref_count} attached reference items cohesively together: {subj}{traits}. "
                    "Strictly preserve their exact shape, labels, colors, and identity without distorting or replacing them."
                )
            else:
                sections.append(
                    f"HERO SUBJECT: Feature the exact attached subject ({subj}{traits}) cleanly integrated into the scene. "
                    "Strictly preserve its real appearance, label, shape, and proportions."
                )
        else:
            subject_text = facts.topic_or_product or (raw_user_prompt or "").strip()
            if subject_text:
                sections.append(f"HERO SUBJECT & CORE CONCEPT: {subject_text}.")

        # Preserve explicit user visual cues
        if facts.explicit_visual_requests:
            sections.append(
                f"MUST-INCLUDE USER DETAILS: {', '.join(facts.explicit_visual_requests[:6])}."
            )

        # 3. Supporting props, setting, lighting & palette
        if direction.visual_elements:
            sections.append(f"SUPPORTING VISUAL ELEMENTS: {', '.join(direction.visual_elements[:6])}.")
        sections.append(f"ENVIRONMENT & BACKGROUND: {direction.background_and_setting}.")
        sections.append(f"COMPOSITION & HIERARCHY: {direction.composition_layout}.")
        sections.append(f"LIGHTING & MOOD: {direction.lighting_and_mood}.")

        palette_items = list(direction.color_palette or [])
        if use_brand_kit and brand and any(brand.values()):
            brand_colors = [c for c in [brand.get("primary_color"), brand.get("secondary_color"), brand.get("accent_color")] if c]
            if brand_colors:
                palette_items = brand_colors + [c for c in palette_items if c not in brand_colors]
            if brand.get("logo_url"):
                sections.append("LAYOUT MARGIN: Keep the top-right corner uncluttered so a small brand logo badge fits cleanly.")

        if palette_items:
            sections.append(f"COLOR HARMONY: {', '.join(palette_items[:4])}.")

        # Cultural appropriateness when human scenes are in Indian / Hindi / Hinglish context
        combined_text = " ".join([
            raw_user_prompt or "",
            facts.topic_or_product or "",
            facts.occasion_or_theme or "",
            direction.background_and_setting or "",
        ]).lower()
        has_humans = any(k in combined_text for k in _HUMAN_HINTS)
        indian_context = (
            intent.output_language in ("Hindi", "Hinglish")
            or any(k in combined_text for k in ("diwali", "holi", "eid", "navratri", "saree", "lehenga", "kurta", "indian", "india", "₹"))
        )
        if has_humans and indian_context and "indian" not in combined_text:
            sections.append("CASTING: Authentic natural Indian/South Asian features, natural warm skin tones, realistic expressions.")

        # 4. On-Image Typography & Hierarchy (STRICT anti-clutter discipline)
        text_specs: List[str] = []
        brand_label = facts.brand_name or analysis.ai_assumptions.fictional_brand_name
        if on_img.include_text:
            if brand_label and intent.is_commercial_ad:
                text_specs.append(f'subtle clean brand mark or small top header reading "{brand_label}"')
            if on_img.headline:
                text_specs.append(f'bold, crystal-clear headline reading "{on_img.headline}"')
            if on_img.price_or_badge:
                text_specs.append(f'high-contrast circular or pill badge clearly displaying exact price/offer "{on_img.price_or_badge}"')
            if on_img.cta_pill:
                text_specs.append(f'clean bottom CTA pill button reading "{on_img.cta_pill}"')

        if text_specs:
            sections.append(
                f"ON-IMAGE TYPOGRAPHY ({direction.typography_style}): Render ONLY these exact crisp, accurately spelled text elements placed in clean high-contrast negative space with zero overlap on the main subject: "
                + "; ".join(text_specs)
                + ". Do NOT add any extra filler paragraphs, random gibberish letters, or unrequested badges."
            )
        else:
            sections.append(
                "VISUAL PURITY: Clean visual without random text overlays, clutter badges, or gibberish typography."
            )

        # 5. Targeted refinement instruction (if Stage 6 triggered a retry)
        if refinement_instruction:
            sections.append(f"CRITICAL FIX REQUIRED: {refinement_instruction.strip()}.")

        # 6. Safety & quality polish
        sections.append(f"QUALITY & SAFETY: Ultra-sharp focus, commercial print-ready detail, {_SFW_GUARD}.")

        compiled_prompt = " ".join(s.strip() for s in sections if s and s.strip())

        # Keep 'low' quality for fast <30s turnaround on gpt-image-2 while PromptEngineer's concise layout preserves sharp text
        has_text_overlay = bool(text_specs)
        recommended_quality = "low"

        return EngineeredPrompt(
            image_prompt=compiled_prompt[:3000],
            recommended_quality=recommended_quality,
            has_text_overlay=has_text_overlay,
            has_reference_images=has_reference_images,
        )
