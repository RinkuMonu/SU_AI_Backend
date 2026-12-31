"""Pillow-based slide preview renderer matching the generated PPTX layouts and palette."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Callable, Dict, List, Tuple

from PIL import Image, ImageDraw, ImageFont, ImageOps

from tools.ppt_maker.core.themes import ThemePalette, get_dimensions, get_font_spec, get_theme
from tools.ppt_maker.services.media_helper import load_media_images
from tools.ppt_maker.schemas.ppt_schemas import (
    ChartData,
    PPTGenerationRequest,
    PresentationContext,
    SlideContent,
)

WINDOWS_FONTS_DIR = Path(r"C:\Windows\Fonts")


class _FontCache:
    """Loads TrueType fonts cleanly with caching and safe fallback."""

    def __init__(self, stem: str) -> None:
        self.stem = stem
        self._cache: Dict[Tuple[int, bool], ImageFont.FreeTypeFont | ImageFont.ImageFont] = {}

    def get(self, size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
        key = (size, bold)
        if key in self._cache:
            return self._cache[key]

        candidates = (
            [f"{self.stem}b.ttf", f"{self.stem}bd.ttf", "segoeuib.ttf", "arialbd.ttf"]
            if bold
            else [f"{self.stem}.ttf", "segoeui.ttf", "arial.ttf"]
        )
        font: ImageFont.FreeTypeFont | ImageFont.ImageFont | None = None
        for filename in candidates:
            path = WINDOWS_FONTS_DIR / filename
            if path.is_file():
                try:
                    font = ImageFont.truetype(str(path), size=size)
                    break
                except OSError:
                    continue
        if font is None:
            font = ImageFont.load_default()
        self._cache[key] = font
        return font


def _wrap_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_width: int,
    max_lines: int = 4,
) -> List[str]:
    """Word-wrap text into lines that fit within `max_width` pixels."""
    words = text.split()
    if not words:
        return []
    lines: List[str] = []
    current = words[0]
    for word in words[1:]:
        candidate = f"{current} {word}"
        bbox = draw.textbbox((0, 0), candidate, font=font)
        if bbox[2] - bbox[0] <= max_width:
            current = candidate
        else:
            lines.append(current)
            current = word
            if len(lines) >= max_lines:
                break
    if len(lines) < max_lines:
        lines.append(current)
    elif words:
        lines[-1] = lines[-1].rstrip(" .") + "..."
    return lines


def _draw_wrapped(
    draw: ImageDraw.ImageDraw,
    xy: Tuple[int, int],
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    fill: Tuple[int, int, int],
    max_width: int,
    max_lines: int = 4,
    line_gap: int = 6,
    align: str = "left",
) -> int:
    """Draw wrapped text and return final bottom Y coordinate."""
    lines = _wrap_text(draw, text, font, max_width, max_lines=max_lines)
    x, y = xy
    for line in lines:
        bbox = draw.textbbox((0, 0), line, font=font)
        line_w = bbox[2] - bbox[0]
        line_h = max(14, bbox[3] - bbox[1])
        draw_x = x
        if align == "center":
            draw_x = x + (max_width - line_w) // 2
        elif align == "right":
            draw_x = x + max_width - line_w
        draw.text((draw_x, y), line, font=font, fill=fill)
        y += line_h + line_gap
    return y


def _fit_font_size(
    draw: ImageDraw.ImageDraw,
    text: str,
    fonts: _FontCache,
    start_size: int,
    min_size: int,
    bold: bool,
    max_width: int,
    max_lines: int,
) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Step font size down gently until text wraps within `max_lines` without truncating."""
    words = text.split()
    for size in range(start_size, min_size - 1, -2):
        font = fonts.get(size, bold=bold)
        if not words:
            return font
        lines = 1
        current = words[0]
        overflow = False
        for word in words[1:]:
            candidate = f"{current} {word}"
            bbox = draw.textbbox((0, 0), candidate, font=font)
            if bbox[2] - bbox[0] <= max_width:
                current = candidate
            else:
                lines += 1
                current = word
                if lines > max_lines:
                    overflow = True
                    break
        if not overflow:
            return font
    return fonts.get(min_size, bold=bold)


def _blend_rgb(
    fg: Tuple[int, int, int],
    bg: Tuple[int, int, int],
    alpha: float,
) -> Tuple[int, int, int]:
    return (
        int(fg[0] * alpha + bg[0] * (1 - alpha)),
        int(fg[1] * alpha + bg[1] * (1 - alpha)),
        int(fg[2] * alpha + bg[2] * (1 - alpha)),
    )


class PreviewRendererService:
    """Renders PNG preview images for each slide in a `PresentationContext`."""

    def render_deck_previews(
        self,
        context: PresentationContext,
        request: PPTGenerationRequest,
        preview_dir: Path,
        slide_visuals: Dict[int, Image.Image] | None = None,
    ) -> List[Path]:
        """Generate `slide_1.png .. slide_N.png` under `preview_dir` and return their paths."""
        preview_dir.mkdir(parents=True, exist_ok=True)
        _, _, width_px, height_px = get_dimensions(request.aspect_ratio)
        theme = get_theme(request.design_theme)
        _, ttf_stem = get_font_spec(request.font_style)
        fonts = _FontCache(ttf_stem)
        layout_style = (getattr(request, "layout_style", "") or "Modern Gradient").strip().lower()

        handlers: Dict[str, Callable] = {
            "title": self._draw_title_slide,
            "bullets": self._draw_bullets_slide,
            "two_column": self._draw_two_column_slide,
            "stats": self._draw_stats_slide,
            "chart": self._draw_chart_slide,
            "table": self._draw_table_slide,
            "timeline": self._draw_timeline_slide,
            "cta": self._draw_cta_slide,
        }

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

        total = len(context.slides)
        paths: List[Path] = []
        for slide in context.slides:
            img = Image.new("RGB", (width_px, height_px), theme.background)
            draw = ImageDraw.Draw(img)
            self._draw_background(draw, width_px, height_px, theme, layout_style)

            visual_img = visuals.get(slide.slide_number)
            handler = handlers.get(slide.layout, self._draw_bullets_slide)
            if slide.layout in {"title", "bullets", "cta"}:
                handler(
                    draw,
                    slide,
                    width_px,
                    height_px,
                    theme,
                    fonts,
                    request,
                    total,
                    canvas_img=img,
                    visual_img=visual_img,
                )
            else:
                handler(draw, slide, width_px, height_px, theme, fonts, request, total)

            if slide.layout != "title":
                self._draw_footer(draw, slide, width_px, height_px, theme, fonts, request, total)

            out_file = preview_dir / f"slide_{slide.slide_number}.png"
            img.save(out_file, format="PNG")
            paths.append(out_file)
        return paths

    def _draw_background(
        self,
        draw: ImageDraw.ImageDraw,
        width_px: int,
        height_px: int,
        theme: ThemePalette,
        layout_style: str,
    ) -> None:
        if "minimal" in layout_style:
            draw.rectangle([0, 0, width_px, 4], fill=theme.primary_accent)
        elif "executive" in layout_style:
            draw.rectangle([0, 0, width_px, 16], fill=theme.primary_accent)
            draw.rectangle([0, 16, 11, height_px], fill=theme.secondary_accent)
            draw.rectangle([62, height_px - 50, width_px - 62, height_px - 48], fill=theme.border)
        elif "bold" in layout_style:
            draw.rectangle([0, 0, 22, height_px], fill=theme.primary_accent)
            draw.rectangle([width_px - 220, 0, width_px, 14], fill=theme.secondary_accent)
            draw.rectangle([width_px - 56, height_px - 12, width_px, height_px], fill=theme.primary_accent)
        else:
            # Modern Gradient: corner ambient orbs + dual-tone top accent bar
            glow_a = _blend_rgb(theme.primary_accent, theme.background, 0.14)
            glow_b = _blend_rgb(theme.secondary_accent, theme.background, 0.11)
            draw.ellipse([width_px - 250, -140, width_px + 180, 290], fill=glow_a)
            draw.ellipse([-140, height_px - 230, 210, height_px + 120], fill=glow_b)
            split_x = int(width_px * 0.6)
            draw.rectangle([0, 0, split_x, 9], fill=theme.primary_accent)
            draw.rectangle([split_x, 0, width_px, 9], fill=theme.secondary_accent)

    def _draw_card(
        self,
        draw: ImageDraw.ImageDraw,
        box: Tuple[int, int, int, int],
        theme: ThemePalette,
        layout_style: str,
        fill: Tuple[int, int, int] | None = None,
        outline: Tuple[int, int, int] | None = None,
        width: int | None = None,
        radius: int = 18,
    ) -> None:
        fill_c = fill or theme.surface
        out_c = outline or theme.border
        w = width if width is not None else (1 if "minimal" in layout_style else (2 if "bold" in layout_style else 1))
        if "executive" in layout_style:
            draw.rectangle(list(box), fill=fill_c, outline=out_c, width=w)
        else:
            r = 10 if "minimal" in layout_style else radius
            draw.rounded_rectangle(list(box), radius=r, fill=fill_c, outline=out_c, width=w)

    def _paste_visual_frame(
        self,
        canvas_img: Image.Image,
        draw: ImageDraw.ImageDraw,
        pil_img: Image.Image,
        box: Tuple[int, int, int, int],
        theme: ThemePalette,
        layout_style: str,
        accent_border: bool = False,
    ) -> None:
        x1, y1, x2, y2 = box
        box_w = max(20, x2 - x1)
        box_h = max(20, y2 - y1)
        border_col = theme.primary_accent if accent_border else theme.border
        self._draw_card(draw, box, theme, layout_style, fill=theme.surface, outline=border_col, width=2, radius=20)

        pad = 8
        inner_w = max(16, box_w - pad * 2)
        inner_h = max(16, box_h - pad * 2)
        img_rgb = pil_img.convert("RGB")
        iw, ih = img_rgb.size
        img_ratio = iw / max(ih, 1)
        box_ratio = inner_w / max(inner_h, 1)
        ratio_diff = max(img_ratio / max(box_ratio, 1e-4), box_ratio / max(img_ratio, 1e-4))

        if ratio_diff <= 1.55:
            fitted = ImageOps.fit(img_rgb, (inner_w, inner_h), method=Image.Resampling.LANCZOS)
            px, py = x1 + pad, y1 + pad
        else:
            scale = min(inner_w / max(iw, 1), inner_h / max(ih, 1))
            nw, nh = max(1, int(iw * scale)), max(1, int(ih * scale))
            fitted = img_rgb.resize((nw, nh), Image.Resampling.LANCZOS)
            px = x1 + (box_w - nw) // 2
            py = y1 + (box_h - nh) // 2

        if "executive" in layout_style:
            canvas_img.paste(fitted, (px, py))
        else:
            mask = Image.new("L", fitted.size, 0)
            mdraw = ImageDraw.Draw(mask)
            mdraw.rounded_rectangle([0, 0, fitted.size[0], fitted.size[1]], radius=12, fill=255)
            canvas_img.paste(fitted, (px, py), mask)

    def export_pdf(self, slide_image_paths: List[Path], pdf_path: Path) -> Path:
        """Combine rendered slide PNGs into a multi-page PDF presentation."""
        if not slide_image_paths:
            raise ValueError("No slide previews available to export PDF.")
        pages = [Image.open(path).convert("RGB") for path in slide_image_paths]
        try:
            pdf_path.parent.mkdir(parents=True, exist_ok=True)
            pages[0].save(
                str(pdf_path),
                format="PDF",
                resolution=150.0,
                save_all=True,
                append_images=pages[1:],
            )
        finally:
            for page in pages:
                page.close()
        return pdf_path

    def _draw_header(
        self,
        draw: ImageDraw.ImageDraw,
        slide: SlideContent,
        width_px: int,
        theme: ThemePalette,
        fonts: _FontCache,
    ) -> int:
        margin_x = 64
        max_w = width_px - margin_x * 2
        y = _draw_wrapped(
            draw,
            (margin_x, 38),
            slide.title,
            fonts.get(34, bold=True),
            theme.text_primary,
            max_w,
            max_lines=2,
            line_gap=6,
        )
        if slide.subtitle:
            y = _draw_wrapped(
                draw,
                (margin_x, y + 4),
                slide.subtitle,
                fonts.get(19, bold=False),
                theme.text_secondary,
                max_w,
                max_lines=2,
                line_gap=4,
            )
        return max(y + 18, 130)

    def _draw_footer(
        self,
        draw: ImageDraw.ImageDraw,
        slide: SlideContent,
        width_px: int,
        height_px: int,
        theme: ThemePalette,
        fonts: _FontCache,
        request: PPTGenerationRequest,
        total: int,
    ) -> None:
        brand = request.brand_name if request.include_brand_logo and request.brand_name else ""
        label = f"{brand}  |  {request.category}" if brand else request.category
        font = fonts.get(14, bold=False)
        draw.text((64, height_px - 38), label, font=font, fill=theme.text_secondary)
        page_label = f"{slide.slide_number} / {total}"
        bbox = draw.textbbox((0, 0), page_label, font=fonts.get(14, bold=True))
        draw.text(
            (width_px - 64 - (bbox[2] - bbox[0]), height_px - 38),
            page_label,
            font=fonts.get(14, bold=True),
            fill=theme.primary_accent,
        )

    def _draw_title_slide(
        self,
        draw: ImageDraw.ImageDraw,
        slide: SlideContent,
        width_px: int,
        height_px: int,
        theme: ThemePalette,
        fonts: _FontCache,
        request: PPTGenerationRequest,
        total: int,
        canvas_img: Image.Image | None = None,
        visual_img: Image.Image | None = None,
    ) -> None:
        margin_x = 56 if width_px < 900 else 84
        is_portrait = height_px > width_px
        layout_style = (getattr(request, "layout_style", "") or "Modern Gradient").strip().lower()

        if is_portrait:
            text_w = width_px - margin_x * 2
            if visual_img is not None and canvas_img is not None:
                self._paste_visual_frame(
                    canvas_img,
                    draw,
                    visual_img,
                    (margin_x, height_px - 440, width_px - margin_x, height_px - 150),
                    theme,
                    layout_style,
                    accent_border=True,
                )
            else:
                panel_x = margin_x
                self._draw_card(
                    draw,
                    (panel_x, height_px - 340, panel_x + text_w, height_px - 170),
                    theme,
                    layout_style,
                    fill=theme.surface,
                    outline=theme.primary_accent,
                    width=2,
                    radius=24,
                )
                _draw_wrapped(
                    draw,
                    (panel_x + 20, height_px - 280),
                    f"{request.presentation_type} • {total} Slides • {request.tone}",
                    fonts.get(20, bold=True),
                    theme.primary_accent,
                    text_w - 40,
                    max_lines=3,
                    align="center",
                )
        else:
            if visual_img is not None and canvas_img is not None:
                panel_w = int(width_px * 0.38)
                panel_x = width_px - panel_w - 64
                self._paste_visual_frame(
                    canvas_img,
                    draw,
                    visual_img,
                    (panel_x, 86, panel_x + panel_w, height_px - 86),
                    theme,
                    layout_style,
                    accent_border=True,
                )
                text_w = panel_x - margin_x - 48
            else:
                panel_w = int(width_px * 0.24)
                panel_x = width_px - panel_w - 64
                self._draw_card(
                    draw,
                    (panel_x, 100, panel_x + panel_w, height_px - 100),
                    theme,
                    layout_style,
                    fill=theme.surface,
                    outline=theme.primary_accent,
                    width=2,
                    radius=24,
                )
                _draw_wrapped(
                    draw,
                    (panel_x + 20, height_px // 2 - 60),
                    f"{request.presentation_type}\n{total} Slides\n{request.tone}",
                    fonts.get(20, bold=True),
                    theme.primary_accent,
                    panel_w - 40,
                    max_lines=4,
                    align="center",
                )
                text_w = panel_x - margin_x - 48

        # Top pill (dynamically sized so text never clips)
        pill_text = f"{request.category.upper()}  •  {request.presentation_type.upper()}"
        pill_font = fonts.get(13, bold=True)
        pb = draw.textbbox((0, 0), pill_text, font=pill_font)
        pill_w = min(text_w, max(220, (pb[2] - pb[0]) + 40))
        self._draw_card(
            draw,
            (margin_x, 108, margin_x + pill_w, 148),
            theme,
            layout_style,
            fill=theme.surface_alt,
            outline=theme.primary_accent,
            width=2,
            radius=16,
        )
        draw.text((margin_x + 18, 120), pill_text, font=pill_font, fill=theme.primary_accent)

        title_font = _fit_font_size(
            draw,
            slide.title,
            fonts,
            start_size=40 if is_portrait else 44,
            min_size=26,
            bold=True,
            max_width=text_w,
            max_lines=3,
        )
        y = _draw_wrapped(
            draw,
            (margin_x, 182),
            slide.title,
            title_font,
            theme.text_primary,
            text_w,
            max_lines=3,
            line_gap=10,
        )
        _draw_wrapped(
            draw,
            (margin_x, y + 18),
            slide.subtitle or f"Prepared for {request.target_audience}",
            fonts.get(21, bold=False),
            theme.text_secondary,
            text_w,
            max_lines=3,
            line_gap=8,
        )

        # Clean meta line (no duplicate Audience!)
        meta_parts: List[str] = []
        if request.include_brand_logo and request.brand_name:
            meta_parts.append(f"Presented by {request.brand_name}")
        if request.target_audience:
            meta_parts.append(f"Audience: {request.target_audience}")
        meta_parts.append(f"{total} Slides")
        draw.text(
            (margin_x, height_px - 98),
            "   •   ".join(meta_parts),
            font=fonts.get(15, bold=True),
            fill=theme.secondary_accent,
        )

    def _draw_bullets_slide(
        self,
        draw: ImageDraw.ImageDraw,
        slide: SlideContent,
        width_px: int,
        height_px: int,
        theme: ThemePalette,
        fonts: _FontCache,
        request: PPTGenerationRequest,
        total: int,
        canvas_img: Image.Image | None = None,
        visual_img: Image.Image | None = None,
    ) -> None:
        top_y = self._draw_header(draw, slide, width_px, theme, fonts)
        margin_x = 64
        usable_w = width_px - margin_x * 2
        avail_h = height_px - top_y - 68
        is_portrait = height_px > width_px
        layout_style = (getattr(request, "layout_style", "") or "Modern Gradient").strip().lower()

        if visual_img is not None and canvas_img is not None:
            if is_portrait:
                img_h = min(290, int(avail_h * 0.34))
                bullets_h = avail_h - img_h - 24
                card_w = usable_w
                self._paste_visual_frame(
                    canvas_img,
                    draw,
                    visual_img,
                    (margin_x, top_y + bullets_h + 20, margin_x + usable_w, top_y + avail_h),
                    theme,
                    layout_style,
                )
            else:
                visual_w = int(width_px * 0.33)
                card_w = usable_w - visual_w - 32
                bullets_h = avail_h
                self._paste_visual_frame(
                    canvas_img,
                    draw,
                    visual_img,
                    (margin_x + card_w + 32, top_y, margin_x + usable_w, top_y + avail_h),
                    theme,
                    layout_style,
                )
        else:
            card_w = usable_w
            bullets_h = avail_h

        items = slide.bullets or [slide.subtitle or slide.title]
        gap = 14
        row_h = min(98, (bullets_h - gap * max(0, len(items) - 1)) // max(1, len(items)))
        base_fs = 16 if (visual_img is not None and len(items) >= 4) else 18

        for idx, bullet in enumerate(items):
            y = top_y + idx * (row_h + gap)
            if "minimal" in layout_style:
                draw.rectangle([margin_x, y + 12, margin_x + 6, y + row_h - 12], fill=theme.primary_accent)
                draw.rectangle([margin_x, y + row_h - 2, margin_x + card_w, y + row_h], fill=theme.border)
                b_font = _fit_font_size(draw, bullet, fonts, base_fs, 13, False, card_w - 32, 3)
                _draw_wrapped(
                    draw,
                    (margin_x + 22, y + max(10, (row_h - 24) // 2 - 4)),
                    bullet,
                    b_font,
                    theme.text_primary,
                    card_w - 30,
                    max_lines=3,
                )
                continue

            self._draw_card(
                draw,
                (margin_x, y, margin_x + card_w, y + row_h),
                theme,
                layout_style,
                fill=theme.surface,
                outline=theme.border,
                radius=16,
            )
            bx = margin_x + 18
            by = y + (row_h - 36) // 2
            badge_col = theme.secondary_accent if ("bold" in layout_style and idx % 2 == 1) else theme.primary_accent
            draw.rounded_rectangle([bx, by, bx + 36, by + 36], radius=10, fill=badge_col)
            num_color = theme.background if theme.is_dark else (255, 255, 255)
            draw.text((bx + 12, by + 7), str(idx + 1), font=fonts.get(17, bold=True), fill=num_color)
            b_font = _fit_font_size(draw, bullet, fonts, base_fs, 13, False, card_w - 92, 3)
            _draw_wrapped(
                draw,
                (bx + 52, y + max(10, (row_h - 26) // 2 - 5)),
                bullet,
                b_font,
                theme.text_primary,
                card_w - 92,
                max_lines=3,
            )

    def _draw_two_column_slide(
        self,
        draw: ImageDraw.ImageDraw,
        slide: SlideContent,
        width_px: int,
        height_px: int,
        theme: ThemePalette,
        fonts: _FontCache,
        request: PPTGenerationRequest,
        total: int,
    ) -> None:
        top_y = self._draw_header(draw, slide, width_px, theme, fonts)
        margin_x = 56 if width_px < 900 else 64
        usable_w = width_px - margin_x * 2
        avail_h = height_px - top_y - 68

        if height_px > width_px:
            gap = 24
            col_h = (avail_h - gap) // 2
            columns = [
                (margin_x, top_y, usable_w, col_h, slide.left_heading or "Key Opportunities", slide.left_points, theme.primary_accent),
                (margin_x, top_y + col_h + gap, usable_w, col_h, slide.right_heading or "Execution Strategy", slide.right_points, theme.secondary_accent),
            ]
        else:
            gap = 28
            col_w = (usable_w - gap) // 2
            columns = [
                (margin_x, top_y, col_w, avail_h, slide.left_heading or "Key Opportunities", slide.left_points, theme.primary_accent),
                (margin_x + col_w + gap, top_y, col_w, avail_h, slide.right_heading or "Execution Strategy", slide.right_points, theme.secondary_accent),
            ]

        for x, y_top, col_w, col_h, heading, points, accent in columns:
            draw.rounded_rectangle(
                [x, y_top, x + col_w, y_top + col_h],
                radius=18,
                fill=theme.surface,
                outline=accent,
                width=2,
            )
            draw.rectangle([x + 12, y_top, x + col_w - 12, y_top + 6], fill=accent)
            draw.text((x + 26, y_top + 24), heading, font=fonts.get(22, bold=True), fill=accent)
            y = y_top + 74
            for pt_text in (points or slide.bullets)[:4]:
                draw.ellipse([x + 28, y + 8, x + 36, y + 16], fill=accent)
                y = _draw_wrapped(
                    draw,
                    (x + 48, y),
                    pt_text,
                    fonts.get(17, bold=False),
                    theme.text_primary,
                    col_w - 76,
                    max_lines=3,
                )
                y += 14

    def _draw_stats_slide(
        self,
        draw: ImageDraw.ImageDraw,
        slide: SlideContent,
        width_px: int,
        height_px: int,
        theme: ThemePalette,
        fonts: _FontCache,
        request: PPTGenerationRequest,
        total: int,
    ) -> None:
        top_y = self._draw_header(draw, slide, width_px, theme, fonts)
        margin_x = 64
        stats = slide.stats[:4]
        count = max(1, len(stats))
        gap = 24
        card_w = (width_px - margin_x * 2 - gap * (count - 1)) // count
        card_h = 245 if slide.bullets else (height_px - top_y - 78)

        for idx, stat in enumerate(stats):
            x = margin_x + idx * (card_w + gap)
            accent = theme.primary_accent if idx % 2 == 0 else theme.secondary_accent
            draw.rounded_rectangle(
                [x, top_y, x + card_w, top_y + card_h],
                radius=18,
                fill=theme.surface,
                outline=accent,
                width=2,
            )
            _draw_wrapped(
                draw,
                (x + 16, top_y + 28),
                stat.value,
                fonts.get(38, bold=True),
                accent,
                card_w - 32,
                max_lines=1,
                align="center",
            )
            _draw_wrapped(
                draw,
                (x + 16, top_y + 105),
                stat.label,
                fonts.get(18, bold=True),
                theme.text_primary,
                card_w - 32,
                max_lines=2,
                align="center",
            )
            if stat.detail:
                _draw_wrapped(
                    draw,
                    (x + 16, top_y + 162),
                    stat.detail,
                    fonts.get(14, bold=False),
                    theme.text_secondary,
                    card_w - 32,
                    max_lines=2,
                    align="center",
                )

        if slide.bullets:
            notes_y = top_y + card_h + 24
            notes_h = height_px - notes_y - 62
            draw.rounded_rectangle(
                [margin_x, notes_y, width_px - margin_x, notes_y + notes_h],
                radius=16,
                fill=theme.surface_alt,
                outline=theme.border,
            )
            y = notes_y + 18
            for item in slide.bullets[:3]:
                draw.ellipse([margin_x + 24, y + 8, margin_x + 32, y + 16], fill=theme.primary_accent)
                y = _draw_wrapped(
                    draw,
                    (margin_x + 44, y),
                    item,
                    fonts.get(16, bold=False),
                    theme.text_primary,
                    width_px - margin_x * 2 - 68,
                    max_lines=2,
                )
                y += 8

    def _draw_chart_slide(
        self,
        draw: ImageDraw.ImageDraw,
        slide: SlideContent,
        width_px: int,
        height_px: int,
        theme: ThemePalette,
        fonts: _FontCache,
        request: PPTGenerationRequest,
        total: int,
    ) -> None:
        if slide.chart is None:
            self._draw_bullets_slide(draw, slide, width_px, height_px, theme, fonts, request, total)
            return

        top_y = self._draw_header(draw, slide, width_px, theme, fonts)
        margin_x = 64
        usable_w = width_px - margin_x * 2
        chart_h = height_px - top_y - 66
        has_insights = bool(slide.bullets)
        chart_w = int(usable_w * (0.63 if has_insights else 1.0))

        draw.rounded_rectangle(
            [margin_x, top_y, margin_x + chart_w, top_y + chart_h],
            radius=18,
            fill=theme.surface,
            outline=theme.border,
        )
        self._draw_chart_graphic(
            draw,
            slide.chart,
            margin_x + 24,
            top_y + 20,
            chart_w - 48,
            chart_h - 40,
            theme,
            fonts,
        )

        if has_insights:
            ins_x = margin_x + chart_w + 24
            ins_w = usable_w - chart_w - 24
            draw.rounded_rectangle(
                [ins_x, top_y, ins_x + ins_w, top_y + chart_h],
                radius=18,
                fill=theme.surface_alt,
                outline=theme.border,
            )
            draw.text((ins_x + 22, top_y + 22), "Key Insights", font=fonts.get(20, bold=True), fill=theme.primary_accent)
            y = top_y + 66
            for bullet in slide.bullets[:4]:
                draw.ellipse([ins_x + 22, y + 7, ins_x + 30, y + 15], fill=theme.primary_accent)
                y = _draw_wrapped(
                    draw,
                    (ins_x + 40, y),
                    bullet,
                    fonts.get(16, bold=False),
                    theme.text_primary,
                    ins_w - 62,
                    max_lines=3,
                )
                y += 14

    def _draw_chart_graphic(
        self,
        draw: ImageDraw.ImageDraw,
        chart: ChartData,
        left: int,
        top: int,
        width: int,
        height: int,
        theme: ThemePalette,
        fonts: _FontCache,
    ) -> None:
        draw.text((left, top), chart.title, font=fonts.get(18, bold=True), fill=theme.text_primary)
        plot_top = top + 40
        plot_bottom = top + height - 48
        plot_left = left + 45
        plot_right = left + width - 16
        plot_h = max(80, plot_bottom - plot_top)
        plot_w = max(120, plot_right - plot_left)

        palette = [theme.primary_accent, theme.secondary_accent, theme.success]
        categories = chart.categories
        all_values = [v for s in chart.series for v in s.values] or [1.0]
        max_val = max(max(all_values), 1e-6)

        if chart.chart_type == "pie":
            values = [max(0.0, v) for v in chart.series[0].values]
            total_val = sum(values) or 1.0
            diameter = min(plot_w - 160, plot_h)
            cx = plot_left + diameter // 2
            cy = plot_top + plot_h // 2
            r = max(40, diameter // 2 - 8)
            start_angle = -90.0
            pie_colors = [theme.primary_accent, theme.secondary_accent, theme.success, (251, 191, 36), (148, 163, 184)]
            for idx, val in enumerate(values):
                sweep = (val / total_val) * 360.0
                color = pie_colors[idx % len(pie_colors)]
                draw.pieslice([cx - r, cy - r, cx + r, cy + r], start=start_angle, end=start_angle + sweep, fill=color, outline=theme.surface, width=2)
                start_angle += sweep
            leg_x = cx + r + 28
            for idx, cat in enumerate(categories):
                ly = plot_top + 16 + idx * 30
                color = pie_colors[idx % len(pie_colors)]
                draw.rectangle([leg_x, ly, leg_x + 14, ly + 14], fill=color)
                draw.text((leg_x + 22, ly - 2), f"{cat[:14]} ({values[idx]:g})", font=fonts.get(13), fill=theme.text_primary)
            return

        # Gridlines for bar/column/line charts
        for step in range(5):
            gy = plot_top + int((plot_h / 4) * step)
            draw.line([plot_left, gy, plot_right, gy], fill=theme.border, width=1)
            tick_val = max_val * (1 - step / 4)
            draw.text((left, gy - 8), f"{tick_val:.0f}", font=fonts.get(12), fill=theme.text_secondary)

        num_cats = len(categories)
        num_series = len(chart.series)

        if chart.chart_type == "line":
            step_x = plot_w / max(1, num_cats - 1)
            for s_idx, series in enumerate(chart.series):
                color = palette[s_idx % len(palette)]
                pts = [
                    (
                        int(plot_left + c_idx * step_x),
                        int(plot_bottom - (max(0.0, series.values[c_idx]) / max_val) * plot_h),
                    )
                    for c_idx in range(num_cats)
                ]
                if len(pts) >= 2:
                    draw.line(pts, fill=color, width=3)
                for px, py in pts:
                    draw.ellipse([px - 5, py - 5, px + 5, py + 5], fill=color)
            for c_idx, cat in enumerate(categories):
                lx = int(plot_left + c_idx * step_x) - 24
                draw.text((lx, plot_bottom + 10), cat[:10], font=fonts.get(12), fill=theme.text_secondary)
            return

        # Column / bar preview (rendered as grouped vertical bars for clarity)
        group_w = plot_w / num_cats
        bar_w = max(12, int((group_w * 0.68) / num_series))
        for c_idx, cat in enumerate(categories):
            group_x = plot_left + c_idx * group_w + group_w * 0.16
            for s_idx, series in enumerate(chart.series):
                val = max(0.0, series.values[c_idx])
                bh = int((val / max_val) * plot_h)
                bx = int(group_x + s_idx * (bar_w + 4))
                by = plot_bottom - bh
                draw.rounded_rectangle(
                    [bx, by, bx + bar_w, plot_bottom],
                    radius=4,
                    fill=palette[s_idx % len(palette)],
                )
            draw.text((int(group_x), plot_bottom + 10), cat[:11], font=fonts.get(12), fill=theme.text_secondary)

    def _draw_table_slide(
        self,
        draw: ImageDraw.ImageDraw,
        slide: SlideContent,
        width_px: int,
        height_px: int,
        theme: ThemePalette,
        fonts: _FontCache,
        request: PPTGenerationRequest,
        total: int,
    ) -> None:
        if slide.table is None:
            self._draw_bullets_slide(draw, slide, width_px, height_px, theme, fonts, request, total)
            return

        top_y = self._draw_header(draw, slide, width_px, theme, fonts)
        margin_x = 64
        table_w = width_px - margin_x * 2
        cols = len(slide.table.headers)
        rows = slide.table.rows
        row_h = min(72, (height_px - top_y - 80) // (len(rows) + 1))
        col_w = table_w // cols

        header_fg = theme.background if theme.is_dark else (255, 255, 255)
        for c_idx, header in enumerate(slide.table.headers):
            x = margin_x + c_idx * col_w
            draw.rectangle([x, top_y, x + col_w - 2, top_y + row_h - 2], fill=theme.primary_accent)
            draw.text((x + 14, top_y + row_h // 2 - 11), header[:26], font=fonts.get(16, bold=True), fill=header_fg)

        for r_idx, row in enumerate(rows, start=1):
            y = top_y + r_idx * row_h
            bg = theme.surface if r_idx % 2 == 1 else theme.surface_alt
            for c_idx, cell in enumerate(row):
                x = margin_x + c_idx * col_w
                draw.rectangle([x, y, x + col_w - 2, y + row_h - 2], fill=bg, outline=theme.border)
                _draw_wrapped(
                    draw,
                    (x + 14, y + 14),
                    cell,
                    fonts.get(15, bold=False),
                    theme.text_primary,
                    col_w - 24,
                    max_lines=2,
                )

    def _draw_timeline_slide(
        self,
        draw: ImageDraw.ImageDraw,
        slide: SlideContent,
        width_px: int,
        height_px: int,
        theme: ThemePalette,
        fonts: _FontCache,
        request: PPTGenerationRequest,
        total: int,
    ) -> None:
        steps = slide.timeline[:4]
        if not steps:
            self._draw_bullets_slide(draw, slide, width_px, height_px, theme, fonts, request, total)
            return

        top_y = self._draw_header(draw, slide, width_px, theme, fonts)
        margin_x = 64
        gap = 22
        count = len(steps)
        card_w = (width_px - margin_x * 2 - gap * (count - 1)) // count
        card_h = height_px - top_y - 125

        draw.rectangle(
            [margin_x + 30, top_y + 38, width_px - margin_x - 30, top_y + 44],
            fill=theme.primary_accent,
        )
        pill_fg = theme.background if theme.is_dark else (255, 255, 255)

        for idx, step in enumerate(steps):
            x = margin_x + idx * (card_w + gap)
            accent = theme.primary_accent if idx % 2 == 0 else theme.secondary_accent
            draw.rounded_rectangle([x + 18, top_y + 18, x + card_w - 18, top_y + 60], radius=14, fill=accent)
            _draw_wrapped(
                draw,
                (x + 22, top_y + 28),
                step.phase,
                fonts.get(16, bold=True),
                pill_fg,
                card_w - 44,
                max_lines=1,
                align="center",
            )
            draw.rounded_rectangle(
                [x, top_y + 80, x + card_w, top_y + 80 + card_h],
                radius=16,
                fill=theme.surface,
                outline=accent,
                width=2,
            )
            y = _draw_wrapped(
                draw,
                (x + 18, top_y + 102),
                step.title,
                fonts.get(18, bold=True),
                theme.text_primary,
                card_w - 36,
                max_lines=2,
            )
            _draw_wrapped(
                draw,
                (x + 18, y + 14),
                step.description,
                fonts.get(15, bold=False),
                theme.text_secondary,
                card_w - 36,
                max_lines=5,
            )

    def _draw_cta_slide(
        self,
        draw: ImageDraw.ImageDraw,
        slide: SlideContent,
        width_px: int,
        height_px: int,
        theme: ThemePalette,
        fonts: _FontCache,
        request: PPTGenerationRequest,
        total: int,
        canvas_img: Image.Image | None = None,
        visual_img: Image.Image | None = None,
    ) -> None:
        is_portrait = height_px > width_px
        layout_style = (getattr(request, "layout_style", "") or "Modern Gradient").strip().lower()

        if visual_img is not None and canvas_img is not None and not is_portrait:
            margin_x = 64
            usable_w = width_px - margin_x * 2
            card_h = height_px - 165
            top_y = 78
            visual_w = int(width_px * 0.33)
            card_w = usable_w - visual_w - 30

            self._draw_card(
                draw,
                (margin_x, top_y, margin_x + card_w, top_y + card_h),
                theme,
                layout_style,
                fill=theme.surface,
                outline=theme.secondary_accent,
                width=2,
                radius=24,
            )
            self._paste_visual_frame(
                canvas_img,
                draw,
                visual_img,
                (margin_x + card_w + 30, top_y, margin_x + usable_w, top_y + card_h),
                theme,
                layout_style,
                accent_border=True,
            )
            title_font = _fit_font_size(draw, slide.title, fonts, 34, 24, True, card_w - 80, 2)
            y = _draw_wrapped(
                draw,
                (margin_x + 40, top_y + 42),
                slide.title,
                title_font,
                theme.text_primary,
                card_w - 80,
                max_lines=2,
                align="left",
            )
            cta_banner = request.cta_text or slide.subtitle
            if cta_banner and cta_banner.strip().lower() == (slide.title or "").strip().lower():
                cta_banner = slide.subtitle if (slide.subtitle or "").strip().lower() != (slide.title or "").strip().lower() else ""
            y += 22
            if cta_banner:
                btn_w = min(card_w - 80, 500)
                bx = margin_x + 40
                draw.rounded_rectangle([bx, y, bx + btn_w, y + 58], radius=16, fill=theme.primary_accent)
                btn_fg = theme.background if theme.is_dark else (255, 255, 255)
                btn_font = _fit_font_size(draw, cta_banner, fonts, 18, 13, True, btn_w - 32, 1)
                _draw_wrapped(
                    draw,
                    (bx + 16, y + 17),
                    cta_banner,
                    btn_font,
                    btn_fg,
                    btn_w - 32,
                    max_lines=1,
                    align="center",
                )
                y += 88
            for bullet in slide.bullets[:4]:
                draw.ellipse([margin_x + 42, y + 9, margin_x + 51, y + 18], fill=theme.primary_accent)
                y = _draw_wrapped(
                    draw,
                    (margin_x + 66, y),
                    bullet,
                    fonts.get(17, bold=False),
                    theme.text_primary,
                    card_w - 110,
                    max_lines=2,
                )
                y += 14
            return

        margin_x = 96
        card_w = width_px - margin_x * 2
        card_h = height_px - 175
        self._draw_card(
            draw,
            (margin_x, 82, margin_x + card_w, 82 + card_h),
            theme,
            layout_style,
            fill=theme.surface,
            outline=theme.secondary_accent,
            width=2,
            radius=24,
        )
        _draw_wrapped(
            draw,
            (margin_x + 48, 122),
            slide.title,
            fonts.get(38, bold=True),
            theme.text_primary,
            card_w - 96,
            max_lines=2,
            align="center",
        )
        cta_banner = request.cta_text or slide.subtitle
        if cta_banner and cta_banner.strip().lower() == (slide.title or "").strip().lower():
            cta_banner = slide.subtitle if (slide.subtitle or "").strip().lower() != (slide.title or "").strip().lower() else ""
        if cta_banner:
            btn_w = min(560, card_w - 120)
            bx = margin_x + (card_w - btn_w) // 2
            draw.rounded_rectangle([bx, 232, bx + btn_w, 294], radius=18, fill=theme.primary_accent)
            btn_fg = theme.background if theme.is_dark else (255, 255, 255)
            btn_font = _fit_font_size(draw, cta_banner, fonts, 20, 14, True, btn_w - 36, 1)
            _draw_wrapped(
                draw,
                (bx + 18, 250),
                cta_banner,
                btn_font,
                btn_fg,
                btn_w - 36,
                max_lines=1,
                align="center",
            )

        y = 335
        for bullet in slide.bullets[:4]:
            draw.ellipse([margin_x + 120, y + 9, margin_x + 129, y + 18], fill=theme.primary_accent)
            y = _draw_wrapped(
                draw,
                (margin_x + 144, y),
                bullet,
                fonts.get(19, bold=False),
                theme.text_primary,
                card_w - 260,
                max_lines=2,
            )
            y += 14
