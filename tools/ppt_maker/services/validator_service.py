"""Validation and normalization pipeline for LLM-generated presentation content."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Tuple

from pydantic import ValidationError

from tools.ppt_maker.schemas.ppt_schemas import (
    ChartData,
    ChartSeries,
    PPTGenerationRequest,
    PresentationContext,
    SlideContent,
    StatItem,
    TableData,
    TimelineStep,
    ValidationReport,
)

HTML_TAG_RE = re.compile(r"<[^>]+>")
BULLET_PREFIX_RE = re.compile(r"^\s*(?:[-*•]+|\d+[.)])\s+")

DENSITY_MAX_BULLETS = {
    "Concise": 4,
    "Balanced": 5,
    "Detailed": 6,
    "In-Depth": 6,
}


class ContentValidationError(ValueError):
    """Raised when LLM or edited presentation context fails non-recoverable validation."""

    def __init__(self, message: str, report: ValidationReport) -> None:
        super().__init__(message)
        self.report = report


def _clean_text(value: Any, max_len: int = 240) -> str:
    """Strip HTML tags, excess whitespace, and leading list markers."""
    if value is None:
        return ""
    text = HTML_TAG_RE.sub("", str(value)).replace("\r", " ").replace("\n", " ")
    text = re.sub(r"\s+", " ", text).strip()
    return text[:max_len].strip()


def _clean_bullets(items: Any, limit: int, max_len: int = 180) -> List[str]:
    """Normalize bullet items and remove empty entries."""
    if not isinstance(items, list):
        return []
    cleaned: List[str] = []
    for item in items:
        text = BULLET_PREFIX_RE.sub("", _clean_text(item, max_len=max_len))
        if text:
            cleaned.append(text)
        if len(cleaned) >= limit:
            break
    return cleaned


def _parse_float(value: Any) -> float | None:
    """Convert numeric or formatted numeric strings like '42.5%' or '$120' into float."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if isinstance(value, str):
        stripped = re.sub(r"[^0-9.\-]", "", value)
        if stripped and stripped not in {"-", ".", "-."}:
            try:
                return float(stripped)
            except ValueError:
                return None
    return None


class ContentValidatorService:
    """Validates, repairs, and scores LLM-generated presentation content before PPTX rendering."""

    def validate(
        self,
        raw_context: Dict[str, Any],
        request: PPTGenerationRequest,
    ) -> Tuple[PresentationContext, ValidationReport]:
        """Validate raw context dict against structural, editorial, and schema rules."""
        checks_passed: List[str] = []
        warnings: List[str] = []
        repairs: List[str] = []
        errors: List[str] = []

        if not isinstance(raw_context, dict):
            errors.append("Root payload must be a JSON object.")
            report = ValidationReport(is_valid=False, score=0, errors=errors)
            raise ContentValidationError("Invalid presentation payload structure.", report)

        raw_slides = raw_context.get("slides")
        if not isinstance(raw_slides, list) or not raw_slides:
            errors.append("Presentation must contain a non-empty 'slides' list.")
            report = ValidationReport(is_valid=False, score=0, errors=errors)
            raise ContentValidationError("Generated context contained no slides.", report)

        checks_passed.append("JSON structure and slides array present")

        deck_title = _clean_text(raw_context.get("deck_title"), 160) or request.topic
        deck_subtitle = _clean_text(raw_context.get("deck_subtitle"), 240) or (
            f"{request.presentation_type} tailored for {request.target_audience}"
        )
        summary = _clean_text(raw_context.get("summary"), 500) or (
            f"{request.number_of_slides}-slide {request.tone.lower()} deck on {request.topic}."
        )

        normalized_slides = self._normalize_slide_count(
            list(raw_slides), request, repairs, warnings
        )
        max_bullets = DENSITY_MAX_BULLETS.get(request.content_density, 5)

        validated_slides: List[SlideContent] = []
        for idx, raw_slide in enumerate(normalized_slides, start=1):
            if not isinstance(raw_slide, dict):
                errors.append(f"Slide {idx} is not an object.")
                continue
            slide_obj = self._validate_single_slide(
                idx=idx,
                total=request.number_of_slides,
                raw_slide=raw_slide,
                request=request,
                max_bullets=max_bullets,
                warnings=warnings,
                repairs=repairs,
                errors=errors,
            )
            if slide_obj is not None:
                validated_slides.append(slide_obj)

        if errors or len(validated_slides) != request.number_of_slides:
            report = ValidationReport(
                is_valid=False,
                score=0,
                checks_passed=checks_passed,
                warnings=warnings,
                repairs_applied=repairs,
                errors=errors or ["Slide count mismatch after validation."],
            )
            raise ContentValidationError("; ".join(report.errors), report)

        checks_passed.extend(
            [
                f"Verified exact slide count ({len(validated_slides)} slides)",
                "Validated slide layouts, chart series alignment, and table columns",
                "Enforced title slide, CTA closing slide, and density constraints",
            ]
        )
        if request.include_speaker_notes:
            checks_passed.append("Verified speaker notes presence across slides")

        try:
            context = PresentationContext(
                deck_title=deck_title,
                deck_subtitle=deck_subtitle,
                summary=summary,
                slides=validated_slides,
            )
        except ValidationError as exc:
            report = ValidationReport(
                is_valid=False,
                score=0,
                checks_passed=checks_passed,
                warnings=warnings,
                repairs_applied=repairs,
                errors=[err["msg"] for err in exc.errors()],
            )
            raise ContentValidationError("Pydantic schema validation failed.", report) from exc

        score = max(65, 100 - len(repairs) * 5 - len(warnings) * 3)
        report = ValidationReport(
            is_valid=True,
            score=score,
            checks_passed=checks_passed,
            warnings=warnings,
            repairs_applied=repairs,
            errors=[],
        )
        return context, report

    def _normalize_slide_count(
        self,
        raw_slides: List[Any],
        request: PPTGenerationRequest,
        repairs: List[str],
        warnings: List[str],
    ) -> List[Any]:
        target = request.number_of_slides
        if len(raw_slides) == target:
            return raw_slides

        if len(raw_slides) > target:
            repairs.append(f"Trimmed {len(raw_slides) - target} extra slide(s) to match {target}.")
            # Keep slide 1 and final slide when trimming
            if target >= 2:
                return [raw_slides[0], *raw_slides[1 : target - 1], raw_slides[-1]]
            return raw_slides[:target]

        missing = target - len(raw_slides)
        repairs.append(f"Added {missing} fallback slide(s) to reach requested {target} slides.")
        warnings.append("LLM returned fewer slides than requested; padded remaining slides.")
        focus_items = [p.strip() for p in request.key_focus_points.split(",") if p.strip()]
        padded = list(raw_slides)
        while len(padded) < target:
            insert_idx = max(1, len(padded) - (1 if request.include_cta else 0))
            topic_hint = (
                focus_items[(insert_idx - 1) % len(focus_items)]
                if focus_items
                else f"Key Pillar {insert_idx}"
            )
            padded.insert(
                insert_idx,
                {
                    "layout": "bullets",
                    "title": f"{topic_hint}: Strategic Breakdown",
                    "subtitle": f"Actionable insights for {request.target_audience}",
                    "bullets": [
                        f"Align {topic_hint.lower()} priorities with measurable business goals",
                        f"Leverage {request.topic} capabilities to accelerate execution",
                        "Track weekly milestones with clear ownership and KPIs",
                    ],
                    "speaker_notes": f"Walk through how {topic_hint} reinforces the core goals of {request.topic}.",
                },
            )
        return padded

    def _validate_single_slide(
        self,
        idx: int,
        total: int,
        raw_slide: Dict[str, Any],
        request: PPTGenerationRequest,
        max_bullets: int,
        warnings: List[str],
        repairs: List[str],
        errors: List[str],
    ) -> SlideContent | None:
        title = _clean_text(raw_slide.get("title"), 140)
        if not title:
            title = request.topic if idx == 1 else f"{request.topic} — Key Insights {idx}"
            repairs.append(f"Slide {idx}: supplied fallback title for empty title.")

        subtitle = _clean_text(raw_slide.get("subtitle"), 220)
        layout = _clean_text(raw_slide.get("layout"), 30).lower() or "bullets"
        valid_layouts = {"title", "bullets", "two_column", "stats", "chart", "table", "timeline", "cta"}
        if layout not in valid_layouts:
            repairs.append(f"Slide {idx}: replaced unsupported layout '{layout}' with 'bullets'.")
            layout = "bullets"

        if idx == 1 and layout != "title":
            repairs.append("Slide 1: enforced 'title' layout for cover slide.")
            layout = "title"
        elif idx == total and request.include_cta and layout != "cta":
            repairs.append(f"Slide {idx}: enforced 'cta' layout for closing slide.")
            layout = "cta"

        if layout == "chart" and not request.include_charts:
            layout = "bullets"
            repairs.append(f"Slide {idx}: converted 'chart' to 'bullets' because charts are disabled.")
        if layout == "table" and not request.include_tables:
            layout = "bullets"
            repairs.append(f"Slide {idx}: converted 'table' to 'bullets' because tables are disabled.")

        bullets = _clean_bullets(raw_slide.get("bullets"), limit=max_bullets)
        raw_bullet_count = len(raw_slide.get("bullets") or []) if isinstance(raw_slide.get("bullets"), list) else 0
        if raw_bullet_count > max_bullets:
            warnings.append(
                f"Slide {idx}: trimmed bullets from {raw_bullet_count} to {max_bullets} ({request.content_density} density)."
            )

        speaker_notes = _clean_text(raw_slide.get("speaker_notes"), 1000) if request.include_speaker_notes else ""
        if request.include_speaker_notes and not speaker_notes:
            speaker_notes = f"Present key points for '{title}' tailored to {request.target_audience}."
            repairs.append(f"Slide {idx}: generated fallback speaker notes.")

        chart_obj = self._validate_chart(idx, raw_slide.get("chart"), repairs) if layout == "chart" else None
        table_obj = self._validate_table(idx, raw_slide.get("table"), repairs) if layout == "table" else None
        stats_items = self._validate_stats(raw_slide.get("stats")) if layout == "stats" else []
        timeline_items = self._validate_timeline(raw_slide.get("timeline")) if layout == "timeline" else []

        left_heading = _clean_text(raw_slide.get("left_heading"), 80)
        right_heading = _clean_text(raw_slide.get("right_heading"), 80)
        left_points = _clean_bullets(raw_slide.get("left_points"), limit=4)
        right_points = _clean_bullets(raw_slide.get("right_points"), limit=4)

        # Degrade structured layouts gracefully if their structured data is absent
        if layout == "chart" and chart_obj is None:
            layout = "bullets"
            repairs.append(f"Slide {idx}: invalid/missing chart data; fell back to 'bullets'.")
        elif layout == "table" and table_obj is None:
            layout = "bullets"
            repairs.append(f"Slide {idx}: invalid/missing table data; fell back to 'bullets'.")
        elif layout == "stats" and len(stats_items) < 2:
            layout = "bullets"
            repairs.append(f"Slide {idx}: insufficient stat cards; fell back to 'bullets'.")
        elif layout == "timeline" and len(timeline_items) < 2:
            layout = "bullets"
            repairs.append(f"Slide {idx}: insufficient timeline steps; fell back to 'bullets'.")
        elif layout == "two_column" and (not left_points or not right_points):
            if len(bullets) >= 2:
                mid = len(bullets) // 2
                left_heading = left_heading or "Key Strengths"
                right_heading = right_heading or "Strategic Actions"
                left_points = bullets[:mid]
                right_points = bullets[mid:]
                repairs.append(f"Slide {idx}: split bullet list across two columns.")
            else:
                layout = "bullets"
                repairs.append(f"Slide {idx}: incomplete two-column content; fell back to 'bullets'.")

        if layout == "cta" and request.include_cta and request.cta_text:
            if not subtitle:
                subtitle = request.cta_text
            if not bullets:
                bullets = [
                    request.cta_text,
                    f"Connect with {request.brand_name or 'our team'} for next steps",
                ]

        if layout == "bullets" and not bullets:
            bullets = [
                f"Core strategic opportunity in {title}",
                f"Designed specifically for {request.target_audience}",
                "Measurable impact and clear implementation path",
            ]
            repairs.append(f"Slide {idx}: supplied fallback bullets for empty slide body.")

        try:
            return SlideContent(
                slide_number=idx,
                layout=layout,  # type: ignore[arg-type]
                title=title,
                subtitle=subtitle,
                bullets=bullets,
                left_heading=left_heading,
                left_points=left_points,
                right_heading=right_heading,
                right_points=right_points,
                stats=stats_items,
                chart=chart_obj,
                table=table_obj,
                timeline=timeline_items,
                speaker_notes=speaker_notes,
                image_query=_clean_text(raw_slide.get("image_query"), 200),
            )
        except ValidationError as exc:
            errors.append(f"Slide {idx} validation error: {exc.errors()[0]['msg']}")
            return None

    def _validate_chart(self, idx: int, raw_chart: Any, repairs: List[str]) -> ChartData | None:
        if not isinstance(raw_chart, dict):
            return None
        categories = [_clean_text(c, 40) for c in (raw_chart.get("categories") or []) if _clean_text(c, 40)]
        raw_series = raw_chart.get("series")
        if len(categories) < 2 or not isinstance(raw_series, list) or not raw_series:
            return None

        categories = categories[:8]
        chart_type = _clean_text(raw_chart.get("chart_type"), 20).lower()
        if chart_type not in {"column", "bar", "line", "pie"}:
            chart_type = "column"

        valid_series: List[ChartSeries] = []
        for s_idx, item in enumerate(raw_series[:3], start=1):
            if not isinstance(item, dict):
                continue
            name = _clean_text(item.get("name"), 60) or f"Series {s_idx}"
            raw_vals = item.get("values")
            if not isinstance(raw_vals, list):
                continue
            parsed_vals = [_parse_float(v) for v in raw_vals]
            clean_vals = [v if v is not None else 0.0 for v in parsed_vals]
            if len(clean_vals) < len(categories):
                clean_vals.extend([0.0] * (len(categories) - len(clean_vals)))
                repairs.append(f"Slide {idx}: padded chart series '{name}' to match {len(categories)} categories.")
            elif len(clean_vals) > len(categories):
                clean_vals = clean_vals[: len(categories)]
                repairs.append(f"Slide {idx}: trimmed chart series '{name}' to match {len(categories)} categories.")
            if any(v != 0.0 for v in clean_vals):
                valid_series.append(ChartSeries(name=name, values=clean_vals))

        if not valid_series:
            return None
        if chart_type == "pie" and len(valid_series) > 1:
            valid_series = [valid_series[0]]

        return ChartData(
            title=_clean_text(raw_chart.get("title"), 120) or "Performance Breakdown",
            chart_type=chart_type,  # type: ignore[arg-type]
            categories=categories,
            series=valid_series,
        )

    def _validate_table(self, idx: int, raw_table: Any, repairs: List[str]) -> TableData | None:
        if not isinstance(raw_table, dict):
            return None
        headers = [_clean_text(h, 45) for h in (raw_table.get("headers") or []) if _clean_text(h, 45)]
        raw_rows = raw_table.get("rows")
        if len(headers) < 2 or not isinstance(raw_rows, list) or not raw_rows:
            return None
        headers = headers[:5]
        col_count = len(headers)

        normalized_rows: List[List[str]] = []
        for row in raw_rows[:6]:
            if not isinstance(row, list):
                continue
            cells = [_clean_text(cell, 90) or "-" for cell in row]
            if len(cells) < col_count:
                cells.extend(["-"] * (col_count - len(cells)))
                repairs.append(f"Slide {idx}: padded table row to {col_count} columns.")
            elif len(cells) > col_count:
                cells = cells[:col_count]
            normalized_rows.append(cells)

        if not normalized_rows:
            return None
        return TableData(headers=headers, rows=normalized_rows)

    def _validate_stats(self, raw_stats: Any) -> List[StatItem]:
        if not isinstance(raw_stats, list):
            return []
        items: List[StatItem] = []
        for entry in raw_stats[:4]:
            if not isinstance(entry, dict):
                continue
            label = _clean_text(entry.get("label"), 50)
            value = _clean_text(entry.get("value"), 30)
            detail = _clean_text(entry.get("detail"), 90)
            if label and value:
                items.append(StatItem(label=label, value=value, detail=detail))
        return items

    def _validate_timeline(self, raw_timeline: Any) -> List[TimelineStep]:
        if not isinstance(raw_timeline, list):
            return []
        steps: List[TimelineStep] = []
        for idx, entry in enumerate(raw_timeline[:4], start=1):
            if not isinstance(entry, dict):
                continue
            phase = _clean_text(entry.get("phase"), 30) or f"Phase {idx}"
            title = _clean_text(entry.get("title"), 60)
            description = _clean_text(entry.get("description"), 140)
            if title:
                steps.append(TimelineStep(phase=phase, title=title, description=description))
        return steps
