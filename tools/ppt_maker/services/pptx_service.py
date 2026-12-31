"""Modular `python-pptx` deck builder supporting multiple themes, aspect ratios, and slide layouts."""

from __future__ import annotations

import io
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, Iterable, List

from PIL import Image, ImageOps

from tools.ppt_maker import ensure_pptx_importable
from tools.ppt_maker.services.media_helper import load_media_images

ensure_pptx_importable()

from pptx import Presentation  # noqa: E402
from pptx.chart.data import CategoryChartData  # noqa: E402
from pptx.dml.color import RGBColor  # noqa: E402
from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION  # noqa: E402
from pptx.enum.shapes import MSO_SHAPE  # noqa: E402
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN  # noqa: E402
from pptx.util import Inches, Pt  # noqa: E402

from tools.ppt_maker.core.themes import ThemePalette, get_dimensions, get_font_spec, get_theme  # noqa: E402
from tools.ppt_maker.schemas.ppt_schemas import (  # noqa: E402
    ChartData,
    PPTGenerationRequest,
    PresentationContext,
    SlideContent,
)


def _rgb(triplet: tuple[int, int, int]) -> RGBColor:
    return RGBColor(triplet[0], triplet[1], triplet[2])


@dataclass(frozen=True)
class RenderContext:
    """Shared styling and geometry context passed to slide layout handlers."""

    prs: Presentation
    theme: ThemePalette
    font_name: str
    width_in: float
    height_in: float
    request: PPTGenerationRequest
    total_slides: int


CHART_TYPE_MAP: Dict[str, XL_CHART_TYPE] = {
    "column": XL_CHART_TYPE.COLUMN_CLUSTERED,
    "bar": XL_CHART_TYPE.BAR_CLUSTERED,
    "line": XL_CHART_TYPE.LINE_MARKERS,
    "pie": XL_CHART_TYPE.PIE,
}


class PPTXGeneratorService:
    """Builds styled `.pptx` files from validated `PresentationContext` objects."""

    def generate_pptx(
        self,
        context: PresentationContext,
        request: PPTGenerationRequest,
        output_path: Path,
        slide_visuals: Dict[int, Image.Image] | None = None,
    ) -> Path:
        """Render the complete presentation and save it to `output_path`."""
        width_in, height_in, _, _ = get_dimensions(request.aspect_ratio)
        theme = get_theme(request.design_theme)
        font_name, _ = get_font_spec(request.font_style)

        prs = Presentation()
        prs.slide_width = Inches(width_in)
        prs.slide_height = Inches(height_in)
        blank_layout = prs.slide_layouts[6]

        ctx = RenderContext(
            prs=prs,
            theme=theme,
            font_name=font_name,
            width_in=width_in,
            height_in=height_in,
            request=request,
            total_slides=len(context.slides),
        )

        # Build slide_number -> PIL.Image map (prefer caller-provided AI/user visuals)
        visuals: Dict[int, Image.Image] = {}
        if slide_visuals is not None:
            visuals = slide_visuals
        else:
            media_images = load_media_images(getattr(request, "media_urls", None))
            if media_images:
                media_idx = 0
                for s in context.slides:
                    if s.layout in {"title", "bullets", "cta"}:
                        visuals[s.slide_number] = media_images[media_idx % len(media_images)]
                        media_idx += 1

        handlers: Dict[str, Callable] = {
            "title": self._render_title_slide,
            "bullets": self._render_bullets_slide,
            "two_column": self._render_two_column_slide,
            "stats": self._render_stats_slide,
            "chart": self._render_chart_slide,
            "table": self._render_table_slide,
            "timeline": self._render_timeline_slide,
            "cta": self._render_cta_slide,
        }

        for slide_data in context.slides:
            slide = prs.slides.add_slide(blank_layout)
            self._apply_background(slide, ctx)
            visual_img = visuals.get(slide_data.slide_number)
            renderer = handlers.get(slide_data.layout, self._render_bullets_slide)
            if slide_data.layout in {"title", "bullets", "cta"}:
                renderer(slide, slide_data, ctx, visual_img=visual_img)
            else:
                renderer(slide, slide_data, ctx)
            if slide_data.layout != "title":
                self._add_footer(slide, slide_data, ctx)
            if request.include_speaker_notes and slide_data.speaker_notes:
                self._add_speaker_notes(slide, slide_data.speaker_notes)

        output_path.parent.mkdir(parents=True, exist_ok=True)
        prs.save(str(output_path))
        return output_path

    def _layout_style(self, ctx: RenderContext) -> str:
        return (getattr(ctx.request, "layout_style", "") or "Modern Gradient").strip().lower()

    def _blend(
        self,
        fg: tuple[int, int, int],
        bg: tuple[int, int, int],
        alpha: float,
    ) -> tuple[int, int, int]:
        return (
            int(fg[0] * alpha + bg[0] * (1 - alpha)),
            int(fg[1] * alpha + bg[1] * (1 - alpha)),
            int(fg[2] * alpha + bg[2] * (1 - alpha)),
        )

    def _add_visual_frame(
        self,
        slide,
        pil_img: Image.Image,
        left: float,
        top: float,
        width: float,
        height: float,
        ctx: RenderContext,
        accent_border: bool = False,
    ) -> None:
        """Render a clean, non-overlapping framed image (smart crop for near-matching aspect ratio)."""
        style = self._layout_style(ctx)
        is_rounded = "executive" not in style
        border_col = ctx.theme.primary_accent if accent_border else ctx.theme.border
        self._add_card(
            slide,
            left,
            top,
            width,
            height,
            ctx,
            fill_color=ctx.theme.surface,
            border_color=border_col,
            rounded=is_rounded,
        )

        pad = 0.08
        inner_w = max(0.5, width - pad * 2)
        inner_h = max(0.5, height - pad * 2)

        img_rgb = pil_img.convert("RGB")
        iw, ih = img_rgb.size
        img_ratio = iw / max(ih, 1)
        box_ratio = inner_w / max(inner_h, 1)
        ratio_diff = max(img_ratio / max(box_ratio, 1e-4), box_ratio / max(img_ratio, 1e-4))

        if ratio_diff <= 1.55:
            target_px_w = max(320, int(inner_w * 200))
            target_px_h = max(320, int(inner_h * 200))
            fitted = ImageOps.fit(img_rgb, (target_px_w, target_px_h), method=Image.Resampling.LANCZOS)
            draw_w, draw_h = inner_w, inner_h
            pos_left, pos_top = left + pad, top + pad
        else:
            fitted = img_rgb
            scale = min(inner_w / max(iw, 1), inner_h / max(ih, 1))
            draw_w = iw * scale
            draw_h = ih * scale
            pos_left = left + (width - draw_w) / 2
            pos_top = top + (height - draw_h) / 2

        buf = io.BytesIO()
        fitted.save(buf, format="PNG")
        buf.seek(0)
        slide.shapes.add_picture(
            buf,
            Inches(pos_left),
            Inches(pos_top),
            width=Inches(draw_w),
            height=Inches(draw_h),
        )

    def _apply_background(self, slide, ctx: RenderContext) -> None:
        fill = slide.background.fill
        fill.solid()
        fill.fore_color.rgb = _rgb(ctx.theme.background)

        style = self._layout_style(ctx)
        if "minimal" in style:
            # Ultra-thin hairline top rule for calm, airy aesthetic
            bar = slide.shapes.add_shape(
                MSO_SHAPE.RECTANGLE,
                Inches(0),
                Inches(0),
                Inches(ctx.width_in),
                Inches(0.04),
            )
            bar.fill.solid()
            bar.fill.fore_color.rgb = _rgb(ctx.theme.primary_accent)
            bar.line.fill.background()
        elif "executive" in style:
            # Thick header band + left corporate accent stripe + subtle footer rule
            top_band = slide.shapes.add_shape(
                MSO_SHAPE.RECTANGLE,
                Inches(0),
                Inches(0),
                Inches(ctx.width_in),
                Inches(0.16),
            )
            top_band.fill.solid()
            top_band.fill.fore_color.rgb = _rgb(ctx.theme.primary_accent)
            top_band.line.fill.background()

            left_stripe = slide.shapes.add_shape(
                MSO_SHAPE.RECTANGLE,
                Inches(0),
                Inches(0.16),
                Inches(0.11),
                Inches(ctx.height_in - 0.16),
            )
            left_stripe.fill.solid()
            left_stripe.fill.fore_color.rgb = _rgb(ctx.theme.secondary_accent)
            left_stripe.line.fill.background()

            rule = slide.shapes.add_shape(
                MSO_SHAPE.RECTANGLE,
                Inches(0.65),
                Inches(ctx.height_in - 0.52),
                Inches(ctx.width_in - 1.3),
                Inches(0.015),
            )
            rule.fill.solid()
            rule.fill.fore_color.rgb = _rgb(ctx.theme.border)
            rule.line.fill.background()
        elif "bold" in style:
            # Bold left block bar + top-right geometric accent + bottom-right chip
            left_bar = slide.shapes.add_shape(
                MSO_SHAPE.RECTANGLE,
                Inches(0),
                Inches(0),
                Inches(0.22),
                Inches(ctx.height_in),
            )
            left_bar.fill.solid()
            left_bar.fill.fore_color.rgb = _rgb(ctx.theme.primary_accent)
            left_bar.line.fill.background()

            top_block = slide.shapes.add_shape(
                MSO_SHAPE.RECTANGLE,
                Inches(ctx.width_in - 2.1),
                Inches(0),
                Inches(2.1),
                Inches(0.14),
            )
            top_block.fill.solid()
            top_block.fill.fore_color.rgb = _rgb(ctx.theme.secondary_accent)
            top_block.line.fill.background()

            corner = slide.shapes.add_shape(
                MSO_SHAPE.RECTANGLE,
                Inches(ctx.width_in - 0.55),
                Inches(ctx.height_in - 0.12),
                Inches(0.55),
                Inches(0.12),
            )
            corner.fill.solid()
            corner.fill.fore_color.rgb = _rgb(ctx.theme.primary_accent)
            corner.line.fill.background()
        else:
            # Modern Gradient (default): layered dual-tone bar + soft corner glow orbs
            glow_a = slide.shapes.add_shape(
                MSO_SHAPE.OVAL,
                Inches(ctx.width_in - 2.6),
                Inches(-1.3),
                Inches(4.2),
                Inches(4.2),
            )
            glow_a.fill.solid()
            glow_a.fill.fore_color.rgb = _rgb(self._blend(ctx.theme.primary_accent, ctx.theme.background, 0.12))
            glow_a.line.fill.background()

            glow_b = slide.shapes.add_shape(
                MSO_SHAPE.OVAL,
                Inches(-1.4),
                Inches(ctx.height_in - 2.2),
                Inches(3.4),
                Inches(3.4),
            )
            glow_b.fill.solid()
            glow_b.fill.fore_color.rgb = _rgb(self._blend(ctx.theme.secondary_accent, ctx.theme.background, 0.10))
            glow_b.line.fill.background()

            bar_left = slide.shapes.add_shape(
                MSO_SHAPE.RECTANGLE,
                Inches(0),
                Inches(0),
                Inches(ctx.width_in * 0.6),
                Inches(0.09),
            )
            bar_left.fill.solid()
            bar_left.fill.fore_color.rgb = _rgb(ctx.theme.primary_accent)
            bar_left.line.fill.background()

            bar_right = slide.shapes.add_shape(
                MSO_SHAPE.RECTANGLE,
                Inches(ctx.width_in * 0.6),
                Inches(0),
                Inches(ctx.width_in * 0.4),
                Inches(0.09),
            )
            bar_right.fill.solid()
            bar_right.fill.fore_color.rgb = _rgb(ctx.theme.secondary_accent)
            bar_right.line.fill.background()

    def _add_card(
        self,
        slide,
        left: float,
        top: float,
        width: float,
        height: float,
        ctx: RenderContext,
        fill_color: tuple[int, int, int] | None = None,
        border_color: tuple[int, int, int] | None = None,
        rounded: bool | None = None,
    ):
        style = self._layout_style(ctx)
        if rounded is None:
            rounded = "executive" not in style
        shape_type = MSO_SHAPE.ROUNDED_RECTANGLE if rounded else MSO_SHAPE.RECTANGLE
        shape = slide.shapes.add_shape(
            shape_type,
            Inches(left),
            Inches(top),
            Inches(width),
            Inches(height),
        )
        if rounded and len(shape.adjustments) > 0:
            shape.adjustments[0] = 0.04 if "minimal" in style else 0.06
        shape.fill.solid()
        shape.fill.fore_color.rgb = _rgb(fill_color or ctx.theme.surface)
        shape.line.color.rgb = _rgb(border_color or ctx.theme.border)
        shape.line.width = Pt(0.75 if "minimal" in style else (1.5 if "bold" in style else 1.0))
        return shape

    def _add_textbox(
        self,
        slide,
        left: float,
        top: float,
        width: float,
        height: float,
        text: str,
        ctx: RenderContext,
        font_size: int = 16,
        bold: bool = False,
        color: tuple[int, int, int] | None = None,
        align: PP_ALIGN = PP_ALIGN.LEFT,
        anchor: MSO_ANCHOR = MSO_ANCHOR.TOP,
    ):
        box = slide.shapes.add_textbox(Inches(left), Inches(top), Inches(width), Inches(height))
        tf = box.text_frame
        tf.word_wrap = True
        tf.vertical_anchor = anchor
        tf.margin_left = Inches(0.06)
        tf.margin_right = Inches(0.06)
        tf.margin_top = Inches(0.04)
        tf.margin_bottom = Inches(0.04)

        p = tf.paragraphs[0]
        p.alignment = align
        run = p.add_run()
        run.text = text
        run.font.name = ctx.font_name
        run.font.size = Pt(font_size)
        run.font.bold = bold
        run.font.color.rgb = _rgb(color or ctx.theme.text_primary)
        return box

    def _add_bullet_paragraphs(
        self,
        slide,
        left: float,
        top: float,
        width: float,
        height: float,
        items: Iterable[str],
        ctx: RenderContext,
        font_size: int = 15,
        bullet_prefix: str = "• ",
        space_after: int = 10,
    ) -> None:
        box = slide.shapes.add_textbox(Inches(left), Inches(top), Inches(width), Inches(height))
        tf = box.text_frame
        tf.word_wrap = True
        tf.margin_left = Inches(0.08)
        tf.margin_right = Inches(0.08)
        tf.margin_top = Inches(0.06)
        tf.margin_bottom = Inches(0.06)

        item_list = list(items)
        for index, item in enumerate(item_list):
            p = tf.paragraphs[0] if index == 0 else tf.add_paragraph()
            p.space_after = Pt(space_after)
            prefix_run = p.add_run()
            prefix_run.text = bullet_prefix
            prefix_run.font.name = ctx.font_name
            prefix_run.font.size = Pt(font_size)
            prefix_run.font.bold = True
            prefix_run.font.color.rgb = _rgb(ctx.theme.primary_accent)

            text_run = p.add_run()
            text_run.text = item
            text_run.font.name = ctx.font_name
            text_run.font.size = Pt(font_size)
            text_run.font.color.rgb = _rgb(ctx.theme.text_primary)

    def _add_slide_header(self, slide, data: SlideContent, ctx: RenderContext) -> float:
        margin_x = 0.7
        content_w = ctx.width_in - margin_x * 2
        self._add_textbox(
            slide,
            margin_x,
            0.42,
            content_w,
            0.55,
            data.title,
            ctx,
            font_size=26,
            bold=True,
            color=ctx.theme.text_primary,
        )
        if data.subtitle:
            self._add_textbox(
                slide,
                margin_x,
                0.98,
                content_w,
                0.42,
                data.subtitle,
                ctx,
                font_size=14,
                color=ctx.theme.text_secondary,
            )
            return 1.55
        return 1.15

    def _add_footer(self, slide, data: SlideContent, ctx: RenderContext) -> None:
        brand = ctx.request.brand_name if ctx.request.include_brand_logo and ctx.request.brand_name else ""
        left_label = f"{brand}  |  {ctx.request.category}" if brand else ctx.request.category
        self._add_textbox(
            slide,
            0.7,
            ctx.height_in - 0.45,
            ctx.width_in * 0.6,
            0.3,
            left_label,
            ctx,
            font_size=10,
            color=ctx.theme.text_secondary,
        )
        self._add_textbox(
            slide,
            ctx.width_in - 2.1,
            ctx.height_in - 0.45,
            1.4,
            0.3,
            f"{data.slide_number} / {ctx.total_slides}",
            ctx,
            font_size=10,
            bold=True,
            color=ctx.theme.primary_accent,
            align=PP_ALIGN.RIGHT,
        )

    def _add_speaker_notes(self, slide, notes: str) -> None:
        notes_slide = slide.notes_slide
        notes_slide.notes_text_frame.text = notes

    def _render_title_slide(
        self,
        slide,
        data: SlideContent,
        ctx: RenderContext,
        visual_img: Image.Image | None = None,
    ) -> None:
        margin_x = 0.75 if ctx.width_in < 8.5 else 0.9
        usable_w = ctx.width_in - margin_x * 2
        is_portrait = ctx.height_in > ctx.width_in

        if is_portrait:
            text_w = usable_w
            if visual_img is not None:
                self._add_visual_frame(
                    slide,
                    visual_img,
                    margin_x,
                    ctx.height_in - 4.35,
                    usable_w,
                    2.85,
                    ctx,
                    accent_border=True,
                )
            else:
                self._add_card(
                    slide,
                    margin_x,
                    ctx.height_in - 3.0,
                    usable_w,
                    1.4,
                    ctx,
                    fill_color=ctx.theme.surface,
                    border_color=ctx.theme.primary_accent,
                )
                self._add_textbox(
                    slide,
                    margin_x + 0.25,
                    ctx.height_in - 2.85,
                    usable_w - 0.5,
                    1.1,
                    f"{ctx.request.presentation_type}  •  {ctx.total_slides} Slides  •  {ctx.request.tone}",
                    ctx,
                    font_size=14,
                    bold=True,
                    color=ctx.theme.primary_accent,
                    align=PP_ALIGN.CENTER,
                    anchor=MSO_ANCHOR.MIDDLE,
                )
        else:
            if visual_img is not None:
                panel_w = min(ctx.width_in * 0.39, 4.9)
                panel_x = ctx.width_in - panel_w - 0.7
                panel_top = 0.95
                panel_h = ctx.height_in - 1.9
                self._add_visual_frame(
                    slide,
                    visual_img,
                    panel_x,
                    panel_top,
                    panel_w,
                    panel_h,
                    ctx,
                    accent_border=True,
                )
                text_w = panel_x - margin_x - 0.5
            else:
                panel_w = 2.75 if ctx.width_in > 11 else 2.0
                panel_x = ctx.width_in - panel_w - 0.65
                self._add_card(
                    slide,
                    panel_x,
                    1.1,
                    panel_w,
                    ctx.height_in - 2.2,
                    ctx,
                    fill_color=ctx.theme.surface,
                    border_color=ctx.theme.primary_accent,
                )
                self._add_textbox(
                    slide,
                    panel_x + 0.2,
                    2.2,
                    panel_w - 0.4,
                    2.8,
                    f"{ctx.request.presentation_type}\n\n{ctx.total_slides} Slides\n{ctx.request.tone}",
                    ctx,
                    font_size=15,
                    bold=True,
                    color=ctx.theme.primary_accent,
                    align=PP_ALIGN.CENTER,
                    anchor=MSO_ANCHOR.MIDDLE,
                )
                text_w = panel_x - margin_x - 0.5

        # Category / Type badge pill (sized dynamically within text column)
        pill_text = f"{ctx.request.category.upper()}  •  {ctx.request.presentation_type.upper()}"
        pill_w = min(text_w, max(2.8, min(5.4, len(pill_text) * 0.088 + 0.55)))
        pill = self._add_card(
            slide,
            margin_x,
            1.18,
            pill_w,
            0.44,
            ctx,
            fill_color=ctx.theme.surface_alt,
            border_color=ctx.theme.primary_accent,
        )
        pill_tf = pill.text_frame
        pill_tf.vertical_anchor = MSO_ANCHOR.MIDDLE
        p = pill_tf.paragraphs[0]
        p.alignment = PP_ALIGN.CENTER
        r = p.add_run()
        r.text = pill_text
        r.font.name = ctx.font_name
        r.font.size = Pt(9)
        r.font.bold = True
        r.font.color.rgb = _rgb(ctx.theme.primary_accent)

        title_len = len(data.title or "")
        if is_portrait:
            title_fs = 28 if title_len > 55 else 32
        else:
            title_fs = 28 if title_len > 62 else (32 if title_len > 42 else 36)

        self._add_textbox(
            slide,
            margin_x,
            1.95,
            text_w,
            1.9,
            data.title,
            ctx,
            font_size=title_fs,
            bold=True,
            color=ctx.theme.text_primary,
        )
        subtitle_text = data.subtitle or f"Prepared for {ctx.request.target_audience}"
        self._add_textbox(
            slide,
            margin_x,
            4.0,
            text_w,
            1.15,
            subtitle_text,
            ctx,
            font_size=16 if is_portrait else 17,
            color=ctx.theme.text_secondary,
        )

        # Clean meta footer line (no duplicate Audience!)
        meta_parts: List[str] = []
        if ctx.request.include_brand_logo and ctx.request.brand_name:
            meta_parts.append(f"Presented by {ctx.request.brand_name}")
        if ctx.request.target_audience:
            meta_parts.append(f"Audience: {ctx.request.target_audience}")
        meta_parts.append(f"{ctx.total_slides} Slides")
        self._add_textbox(
            slide,
            margin_x,
            ctx.height_in - 1.08,
            text_w,
            0.42,
            "   •   ".join(meta_parts),
            ctx,
            font_size=11,
            bold=True,
            color=ctx.theme.secondary_accent,
        )

    def _render_bullets_slide(
        self,
        slide,
        data: SlideContent,
        ctx: RenderContext,
        visual_img: Image.Image | None = None,
    ) -> None:
        top_y = self._add_slide_header(slide, data, ctx)
        margin_x = 0.7
        usable_w = ctx.width_in - margin_x * 2
        avail_h = ctx.height_in - top_y - 0.7
        is_portrait = ctx.height_in > ctx.width_in
        style = self._layout_style(ctx)

        if visual_img is not None:
            if is_portrait:
                img_h = min(2.9, avail_h * 0.34)
                bullets_h = avail_h - img_h - 0.28
                card_w = usable_w
                self._add_visual_frame(
                    slide,
                    visual_img,
                    margin_x,
                    top_y + bullets_h + 0.24,
                    usable_w,
                    img_h,
                    ctx,
                    accent_border=False,
                )
            else:
                visual_w = min(ctx.width_in * 0.35, 4.1)
                card_w = usable_w - visual_w - 0.38
                bullets_h = avail_h
                self._add_visual_frame(
                    slide,
                    visual_img,
                    margin_x + card_w + 0.38,
                    top_y,
                    visual_w,
                    avail_h,
                    ctx,
                    accent_border=False,
                )
        else:
            card_w = usable_w
            bullets_h = avail_h

        items = data.bullets or [data.subtitle or data.title]
        row_gap = 0.16
        row_h = min(1.05, (bullets_h - row_gap * max(0, len(items) - 1)) / max(1, len(items)))
        bullet_fs = 13 if (visual_img is not None and len(items) >= 4) else (14 if len(items) >= 5 else 15)

        for idx, bullet in enumerate(items):
            y = top_y + idx * (row_h + row_gap)
            if "minimal" in style:
                # Minimalist clean: subtle left bar + thin bottom hairline, no heavy box
                accent_bar = slide.shapes.add_shape(
                    MSO_SHAPE.RECTANGLE,
                    Inches(margin_x),
                    Inches(y + 0.12),
                    Inches(0.06),
                    Inches(max(0.28, row_h - 0.24)),
                )
                accent_bar.fill.solid()
                accent_bar.fill.fore_color.rgb = _rgb(ctx.theme.primary_accent)
                accent_bar.line.fill.background()

                divider = slide.shapes.add_shape(
                    MSO_SHAPE.RECTANGLE,
                    Inches(margin_x),
                    Inches(y + row_h - 0.02),
                    Inches(card_w),
                    Inches(0.015),
                )
                divider.fill.solid()
                divider.fill.fore_color.rgb = _rgb(ctx.theme.border)
                divider.line.fill.background()

                self._add_textbox(
                    slide,
                    margin_x + 0.24,
                    y + 0.04,
                    card_w - 0.32,
                    row_h - 0.1,
                    bullet,
                    ctx,
                    font_size=bullet_fs,
                    color=ctx.theme.text_primary,
                    anchor=MSO_ANCHOR.MIDDLE,
                )
                continue

            self._add_card(slide, margin_x, y, card_w, row_h, ctx, fill_color=ctx.theme.surface)

            badge_color = (
                ctx.theme.secondary_accent
                if ("bold" in style and idx % 2 == 1)
                else ctx.theme.primary_accent
            )
            badge = self._add_card(
                slide,
                margin_x + 0.18,
                y + (row_h - 0.42) / 2,
                0.42,
                0.42,
                ctx,
                fill_color=badge_color,
                border_color=badge_color,
            )
            tf = badge.text_frame
            tf.vertical_anchor = MSO_ANCHOR.MIDDLE
            p = tf.paragraphs[0]
            p.alignment = PP_ALIGN.CENTER
            run = p.add_run()
            run.text = str(idx + 1)
            run.font.name = ctx.font_name
            run.font.size = Pt(13)
            run.font.bold = True
            run.font.color.rgb = _rgb(ctx.theme.background if ctx.theme.is_dark else (255, 255, 255))

            self._add_textbox(
                slide,
                margin_x + 0.75,
                y + 0.05,
                card_w - 0.92,
                row_h - 0.1,
                bullet,
                ctx,
                font_size=bullet_fs,
                color=ctx.theme.text_primary,
                anchor=MSO_ANCHOR.MIDDLE,
            )

    def _render_two_column_slide(self, slide, data: SlideContent, ctx: RenderContext) -> None:
        top_y = self._add_slide_header(slide, data, ctx)
        margin_x = 0.7
        usable_w = ctx.width_in - margin_x * 2
        avail_h = ctx.height_in - top_y - 0.7
        is_portrait = ctx.height_in > ctx.width_in

        if is_portrait:
            gap_y = 0.3
            card_h = (avail_h - gap_y) / 2
            columns = [
                (margin_x, top_y, usable_w, card_h, data.left_heading or "Key Opportunities", data.left_points, ctx.theme.primary_accent),
                (margin_x, top_y + card_h + gap_y, usable_w, card_h, data.right_heading or "Execution Strategy", data.right_points, ctx.theme.secondary_accent),
            ]
        else:
            gap = 0.35
            col_w = (usable_w - gap) / 2
            columns = [
                (margin_x, top_y, col_w, avail_h, data.left_heading or "Key Opportunities", data.left_points, ctx.theme.primary_accent),
                (margin_x + col_w + gap, top_y, col_w, avail_h, data.right_heading or "Execution Strategy", data.right_points, ctx.theme.secondary_accent),
            ]

        for col_x, col_y, col_w, card_h, heading, points, accent in columns:
            self._add_card(slide, col_x, col_y, col_w, card_h, ctx, fill_color=ctx.theme.surface, border_color=accent)
            strip = slide.shapes.add_shape(
                MSO_SHAPE.RECTANGLE, Inches(col_x), Inches(col_y), Inches(col_w), Inches(0.1)
            )
            strip.fill.solid()
            strip.fill.fore_color.rgb = _rgb(accent)
            strip.line.fill.background()

            self._add_textbox(
                slide,
                col_x + 0.25,
                col_y + 0.22,
                col_w - 0.5,
                0.45,
                heading,
                ctx,
                font_size=18,
                bold=True,
                color=accent,
            )
            self._add_bullet_paragraphs(
                slide,
                col_x + 0.25,
                col_y + 0.78,
                col_w - 0.5,
                card_h - 0.95,
                points or data.bullets,
                ctx,
                font_size=14,
            )

    def _render_stats_slide(self, slide, data: SlideContent, ctx: RenderContext) -> None:
        top_y = self._add_slide_header(slide, data, ctx)
        margin_x = 0.7
        stats = data.stats[:4]
        count = max(1, len(stats))
        gap = 0.28
        card_w = (ctx.width_in - margin_x * 2 - gap * (count - 1)) / count
        card_h = 2.55 if data.bullets else (ctx.height_in - top_y - 0.85)

        for idx, stat in enumerate(stats):
            x = margin_x + idx * (card_w + gap)
            accent = ctx.theme.primary_accent if idx % 2 == 0 else ctx.theme.secondary_accent
            self._add_card(slide, x, top_y, card_w, card_h, ctx, fill_color=ctx.theme.surface, border_color=accent)
            self._add_textbox(
                slide,
                x + 0.18,
                top_y + 0.25,
                card_w - 0.36,
                0.75,
                stat.value,
                ctx,
                font_size=30,
                bold=True,
                color=accent,
                align=PP_ALIGN.CENTER,
            )
            self._add_textbox(
                slide,
                x + 0.18,
                top_y + 1.12,
                card_w - 0.36,
                0.55,
                stat.label,
                ctx,
                font_size=14,
                bold=True,
                color=ctx.theme.text_primary,
                align=PP_ALIGN.CENTER,
            )
            if stat.detail:
                self._add_textbox(
                    slide,
                    x + 0.18,
                    top_y + 1.7,
                    card_w - 0.36,
                    0.7,
                    stat.detail,
                    ctx,
                    font_size=11,
                    color=ctx.theme.text_secondary,
                    align=PP_ALIGN.CENTER,
                )

        if data.bullets:
            notes_y = top_y + card_h + 0.3
            notes_h = ctx.height_in - notes_y - 0.65
            self._add_card(slide, margin_x, notes_y, ctx.width_in - margin_x * 2, notes_h, ctx, fill_color=ctx.theme.surface_alt)
            self._add_bullet_paragraphs(
                slide,
                margin_x + 0.25,
                notes_y + 0.12,
                ctx.width_in - margin_x * 2 - 0.5,
                notes_h - 0.2,
                data.bullets,
                ctx,
                font_size=14,
                space_after=6,
            )

    def _render_chart_slide(self, slide, data: SlideContent, ctx: RenderContext) -> None:
        top_y = self._add_slide_header(slide, data, ctx)
        if data.chart is None:
            self._render_bullets_slide(slide, data, ctx)
            return

        margin_x = 0.7
        usable_w = ctx.width_in - margin_x * 2
        chart_h = ctx.height_in - top_y - 0.72
        has_insights = bool(data.bullets)
        chart_w = usable_w * (0.63 if has_insights else 1.0)

        self._add_card(slide, margin_x, top_y, chart_w, chart_h, ctx, fill_color=ctx.theme.surface)
        self._embed_native_chart(slide, data.chart, margin_x + 0.15, top_y + 0.12, chart_w - 0.3, chart_h - 0.24, ctx)

        if has_insights:
            ins_x = margin_x + chart_w + 0.28
            ins_w = usable_w - chart_w - 0.28
            self._add_card(slide, ins_x, top_y, ins_w, chart_h, ctx, fill_color=ctx.theme.surface_alt)
            self._add_textbox(
                slide,
                ins_x + 0.2,
                top_y + 0.2,
                ins_w - 0.4,
                0.4,
                "Key Insights",
                ctx,
                font_size=16,
                bold=True,
                color=ctx.theme.primary_accent,
            )
            self._add_bullet_paragraphs(
                slide,
                ins_x + 0.2,
                top_y + 0.7,
                ins_w - 0.4,
                chart_h - 0.85,
                data.bullets,
                ctx,
                font_size=13,
            )

    def _embed_native_chart(
        self,
        slide,
        chart: ChartData,
        left: float,
        top: float,
        width: float,
        height: float,
        ctx: RenderContext,
    ) -> None:
        chart_data = CategoryChartData()
        chart_data.categories = chart.categories
        for series in chart.series:
            chart_data.add_series(series.name, tuple(series.values))

        xl_type = CHART_TYPE_MAP.get(chart.chart_type, XL_CHART_TYPE.COLUMN_CLUSTERED)
        chart_frame = slide.shapes.add_chart(
            xl_type,
            Inches(left),
            Inches(top),
            Inches(width),
            Inches(height),
            chart_data,
        )
        chart_obj = chart_frame.chart
        chart_obj.has_title = True
        chart_obj.chart_title.text_frame.text = chart.title
        for paragraph in chart_obj.chart_title.text_frame.paragraphs:
            for run in paragraph.runs:
                run.font.name = ctx.font_name
                run.font.size = Pt(13)
                run.font.bold = True
                run.font.color.rgb = _rgb(ctx.theme.text_primary)

        chart_obj.has_legend = len(chart.series) > 1 or chart.chart_type == "pie"
        if chart_obj.has_legend:
            chart_obj.legend.position = XL_LEGEND_POSITION.BOTTOM
            chart_obj.legend.include_in_layout = False
            chart_obj.legend.font.name = ctx.font_name
            chart_obj.legend.font.size = Pt(10)
            chart_obj.legend.font.color.rgb = _rgb(ctx.theme.text_secondary)

        palette = [ctx.theme.primary_accent, ctx.theme.secondary_accent, ctx.theme.success]
        plot = chart_obj.plots[0]
        if chart.chart_type != "pie":
            for s_idx, series in enumerate(plot.series):
                series.format.fill.solid()
                series.format.fill.fore_color.rgb = _rgb(palette[s_idx % len(palette)])
            try:
                chart_obj.category_axis.tick_labels.font.size = Pt(10)
                chart_obj.category_axis.tick_labels.font.color.rgb = _rgb(ctx.theme.text_secondary)
                chart_obj.value_axis.tick_labels.font.size = Pt(10)
                chart_obj.value_axis.tick_labels.font.color.rgb = _rgb(ctx.theme.text_secondary)
            except Exception:
                pass

    def _render_table_slide(self, slide, data: SlideContent, ctx: RenderContext) -> None:
        top_y = self._add_slide_header(slide, data, ctx)
        if data.table is None:
            self._render_bullets_slide(slide, data, ctx)
            return

        margin_x = 0.7
        table_w = ctx.width_in - margin_x * 2
        rows_count = len(data.table.rows) + 1
        cols_count = len(data.table.headers)
        table_h = min(ctx.height_in - top_y - 0.85, rows_count * 0.72)

        table_shape = slide.shapes.add_table(
            rows_count,
            cols_count,
            Inches(margin_x),
            Inches(top_y + 0.1),
            Inches(table_w),
            Inches(table_h),
        )
        table = table_shape.table

        for col_idx, header in enumerate(data.table.headers):
            cell = table.cell(0, col_idx)
            cell.fill.solid()
            cell.fill.fore_color.rgb = _rgb(ctx.theme.primary_accent)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            p = cell.text_frame.paragraphs[0]
            p.alignment = PP_ALIGN.LEFT
            run = p.add_run()
            run.text = header
            run.font.name = ctx.font_name
            run.font.size = Pt(13)
            run.font.bold = True
            run.font.color.rgb = _rgb(ctx.theme.background if ctx.theme.is_dark else (255, 255, 255))

        for r_idx, row in enumerate(data.table.rows, start=1):
            row_fill = ctx.theme.surface if r_idx % 2 == 1 else ctx.theme.surface_alt
            for c_idx, value in enumerate(row):
                cell = table.cell(r_idx, c_idx)
                cell.fill.solid()
                cell.fill.fore_color.rgb = _rgb(row_fill)
                cell.vertical_anchor = MSO_ANCHOR.MIDDLE
                p = cell.text_frame.paragraphs[0]
                p.alignment = PP_ALIGN.LEFT
                run = p.add_run()
                run.text = value
                run.font.name = ctx.font_name
                run.font.size = Pt(12)
                run.font.color.rgb = _rgb(ctx.theme.text_primary)

    def _render_timeline_slide(self, slide, data: SlideContent, ctx: RenderContext) -> None:
        top_y = self._add_slide_header(slide, data, ctx)
        steps = data.timeline[:4]
        if not steps:
            self._render_bullets_slide(slide, data, ctx)
            return

        margin_x = 0.7
        gap = 0.25
        count = len(steps)
        card_w = (ctx.width_in - margin_x * 2 - gap * (count - 1)) / count
        card_h = ctx.height_in - top_y - 1.05

        # Connecting horizontal connector line
        line = slide.shapes.add_shape(
            MSO_SHAPE.RECTANGLE,
            Inches(margin_x + 0.3),
            Inches(top_y + 0.45),
            Inches(ctx.width_in - margin_x * 2 - 0.6),
            Inches(0.06),
        )
        line.fill.solid()
        line.fill.fore_color.rgb = _rgb(ctx.theme.primary_accent)
        line.line.fill.background()

        for idx, step in enumerate(steps):
            x = margin_x + idx * (card_w + gap)
            accent = ctx.theme.primary_accent if idx % 2 == 0 else ctx.theme.secondary_accent

            pill = self._add_card(slide, x + 0.2, top_y + 0.2, card_w - 0.4, 0.48, ctx, fill_color=accent, border_color=accent)
            p = pill.text_frame.paragraphs[0]
            p.alignment = PP_ALIGN.CENTER
            pill.text_frame.vertical_anchor = MSO_ANCHOR.MIDDLE
            run = p.add_run()
            run.text = step.phase
            run.font.name = ctx.font_name
            run.font.size = Pt(12)
            run.font.bold = True
            run.font.color.rgb = _rgb(ctx.theme.background if ctx.theme.is_dark else (255, 255, 255))

            self._add_card(slide, x, top_y + 0.85, card_w, card_h - 0.4, ctx, fill_color=ctx.theme.surface, border_color=accent)
            self._add_textbox(
                slide,
                x + 0.16,
                top_y + 1.05,
                card_w - 0.32,
                0.75,
                step.title,
                ctx,
                font_size=15,
                bold=True,
                color=ctx.theme.text_primary,
            )
            self._add_textbox(
                slide,
                x + 0.16,
                top_y + 1.85,
                card_w - 0.32,
                card_h - 1.6,
                step.description,
                ctx,
                font_size=12,
                color=ctx.theme.text_secondary,
            )

    def _render_cta_slide(
        self,
        slide,
        data: SlideContent,
        ctx: RenderContext,
        visual_img: Image.Image | None = None,
    ) -> None:
        is_portrait = ctx.height_in > ctx.width_in
        if visual_img is not None and not is_portrait:
            margin_x = 0.75
            usable_w = ctx.width_in - margin_x * 2
            card_h = ctx.height_in - 1.7
            top_y = 0.85
            visual_w = min(ctx.width_in * 0.35, 4.1)
            card_w = usable_w - visual_w - 0.35

            self._add_card(
                slide,
                margin_x,
                top_y,
                card_w,
                card_h,
                ctx,
                fill_color=ctx.theme.surface,
                border_color=ctx.theme.secondary_accent,
            )
            self._add_visual_frame(
                slide,
                visual_img,
                margin_x + card_w + 0.35,
                top_y,
                visual_w,
                card_h,
                ctx,
                accent_border=True,
            )

            self._add_textbox(
                slide,
                margin_x + 0.45,
                top_y + 0.45,
                card_w - 0.9,
                0.95,
                data.title,
                ctx,
                font_size=28,
                bold=True,
                color=ctx.theme.text_primary,
                align=PP_ALIGN.LEFT,
            )
            cta_banner = ctx.request.cta_text or data.subtitle
            if cta_banner and cta_banner.strip().lower() == (data.title or "").strip().lower():
                cta_banner = data.subtitle if (data.subtitle or "").strip().lower() != (data.title or "").strip().lower() else ""
            content_y = top_y + 1.55
            if cta_banner:
                btn_w = min(card_w - 0.9, 5.2)
                btn = self._add_card(
                    slide,
                    margin_x + 0.45,
                    content_y,
                    btn_w,
                    0.66,
                    ctx,
                    fill_color=ctx.theme.primary_accent,
                    border_color=ctx.theme.primary_accent,
                )
                btn.text_frame.vertical_anchor = MSO_ANCHOR.MIDDLE
                p = btn.text_frame.paragraphs[0]
                p.alignment = PP_ALIGN.CENTER
                r = p.add_run()
                r.text = cta_banner
                r.font.name = ctx.font_name
                r.font.size = Pt(14)
                r.font.bold = True
                r.font.color.rgb = _rgb(ctx.theme.background if ctx.theme.is_dark else (255, 255, 255))
                content_y += 0.95

            if data.bullets:
                self._add_bullet_paragraphs(
                    slide,
                    margin_x + 0.45,
                    content_y,
                    card_w - 0.9,
                    max(1.2, (top_y + card_h) - content_y - 0.3),
                    data.bullets,
                    ctx,
                    font_size=14,
                    space_after=10,
                )
            return

        margin_x = 1.0
        card_w = ctx.width_in - margin_x * 2
        card_h = ctx.height_in - 1.9
        self._add_card(
            slide,
            margin_x,
            0.85,
            card_w,
            card_h,
            ctx,
            fill_color=ctx.theme.surface,
            border_color=ctx.theme.secondary_accent,
        )

        self._add_textbox(
            slide,
            margin_x + 0.5,
            1.2,
            card_w - 1.0,
            0.9,
            data.title,
            ctx,
            font_size=32,
            bold=True,
            color=ctx.theme.text_primary,
            align=PP_ALIGN.CENTER,
        )
        cta_banner = ctx.request.cta_text or data.subtitle
        if cta_banner and cta_banner.strip().lower() == (data.title or "").strip().lower():
            cta_banner = data.subtitle if (data.subtitle or "").strip().lower() != (data.title or "").strip().lower() else ""
        if cta_banner:
            btn_w = min(5.8, card_w - 0.8)
            btn = self._add_card(
                slide,
                margin_x + (card_w - btn_w) / 2,
                2.25,
                btn_w,
                0.72,
                ctx,
                fill_color=ctx.theme.primary_accent,
                border_color=ctx.theme.primary_accent,
            )
            btn.text_frame.vertical_anchor = MSO_ANCHOR.MIDDLE
            p = btn.text_frame.paragraphs[0]
            p.alignment = PP_ALIGN.CENTER
            r = p.add_run()
            r.text = cta_banner
            r.font.name = ctx.font_name
            r.font.size = Pt(16)
            r.font.bold = True
            r.font.color.rgb = _rgb(ctx.theme.background if ctx.theme.is_dark else (255, 255, 255))

        if data.bullets:
            self._add_bullet_paragraphs(
                slide,
                margin_x + 1.1,
                3.35,
                card_w - 2.2,
                card_h - 2.8,
                data.bullets,
                ctx,
                font_size=15,
                space_after=12,
            )
