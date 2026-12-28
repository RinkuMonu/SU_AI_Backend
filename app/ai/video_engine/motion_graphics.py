import hashlib
import io
import logging
import os
import re
from typing import Dict, List, Optional, Tuple
import httpx
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

_log = logging.getLogger(__name__)

_CANVAS_SIZES: Dict[str, Tuple[int, int]] = {
    "9:16": (1080, 1920),
    "1:1": (1080, 1080),
    "16:9": (1920, 1080),
    "4:5": (1080, 1350),
}


def _hex_to_rgb(hex_color: Optional[str], fallback: Tuple[int, int, int]) -> Tuple[int, int, int]:
    if not hex_color or not isinstance(hex_color, str):
        return fallback
    h = hex_color.strip().lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    if len(h) == 6:
        try:
            return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
        except ValueError:
            pass
    return fallback


def _load_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        [
            "C:/Windows/Fonts/segoeuib.ttf",
            "C:/Windows/Fonts/arialbd.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        ]
        if bold
        else [
            "C:/Windows/Fonts/segoeui.ttf",
            "C:/Windows/Fonts/arial.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        ]
    )
    for path in candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                pass
    return ImageFont.load_default()


def _create_gradient_backdrop(w: int, h: int, c1: Tuple[int, int, int], c2: Tuple[int, int, int]) -> Image.Image:
    base = Image.new("RGB", (w, h), c1)
    top = Image.new("RGB", (w, h), c2)
    mask = Image.new("L", (1, h))
    px = mask.load()
    for y in range(h):
        px[0, y] = int(255 * (y / max(1, h - 1)))
    mask_full = mask.resize((w, h), Image.Resampling.BILINEAR)
    base.paste(top, (0, 0), mask_full)

    # Subtle ambient glow circle behind center
    glow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(glow)
    rad = int(min(w, h) * 0.45)
    cx, cy = w // 2, int(h * 0.44)
    draw.ellipse([cx - rad, cy - rad, cx + rad, cy + rad], fill=(min(255, c1[0] + 60), min(255, c1[1] + 60), min(255, c1[2] + 60), 65))
    glow = glow.filter(ImageFilter.GaussianBlur(radius=90))
    out = base.convert("RGBA")
    out.alpha_composite(glow)
    return out.convert("RGB")


async def _load_local_or_remote_image(ref: Optional[str]) -> Optional[Image.Image]:
    if not ref or not isinstance(ref, str):
        return None
    val = ref.strip()
    if not val:
        return None
    if val.startswith("data:image/") and "," in val:
        import base64
        try:
            raw = base64.b64decode(val.split(",", 1)[1])
            return Image.open(io.BytesIO(raw)).convert("RGBA")
        except Exception:
            return None
    if "uploads/" in val:
        rel = val.split("uploads/", 1)[-1].split("?")[0]
        local = os.path.join(os.getcwd(), "uploads", rel)
        if not os.path.exists(local):
            try:
                from app.services.media_store import restore_media_from_db
                await restore_media_from_db(rel)
            except Exception:
                pass
        if os.path.exists(local):
            with Image.open(local) as im:
                return im.convert("RGBA")
    clean = val.lstrip("/\\")
    if os.path.exists(clean):
        with Image.open(clean) as im:
            return im.convert("RGBA")
    if val.startswith(("http://", "https://")):
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                r = await client.get(val, follow_redirects=True)
                if r.status_code == 200 and len(r.content) > 500:
                    with Image.open(io.BytesIO(r.content)) as im:
                        return im.convert("RGBA")
        except Exception:
            pass
    return None


def _draw_centered_wrapped(
    draw: ImageDraw.ImageDraw,
    text: str,
    y_start: int,
    max_w: int,
    font: ImageFont.ImageFont,
    fill: Tuple[int, int, int],
    line_spacing: int = 12,
) -> int:
    words = (text or "").strip().split()
    if not words:
        return y_start
    lines: List[str] = []
    curr: List[str] = []
    for w in words:
        test = " ".join(curr + [w])
        bbox = draw.textbbox((0, 0), test, font=font)
        if (bbox[2] - bbox[0]) <= max_w or not curr:
            curr.append(w)
        else:
            lines.append(" ".join(curr))
            curr = [w]
    if curr:
        lines.append(" ".join(curr))

    y = y_start
    canvas_w = int(max_w / 0.84)
    for line in lines[:4]:
        bbox = draw.textbbox((0, 0), line, font=font)
        tw = bbox[2] - bbox[0]
        th = bbox[3] - bbox[1]
        x = (canvas_w - tw) // 2
        draw.text((x, y), line, font=font, fill=fill)
        y += th + line_spacing
    return y


class MotionGraphicsEngine:
    """
    Reusable Pillow + FFmpeg-ready programmatic asset generator:
    - Product Showcase Cards (keeps uploaded product 100% unstretched & authentic)
    - Promotional / Benefit Typography Cards (zero unverified facts)
    - Brand Ending Screens (logo + brand name + tagline + CTA pill)
    Includes deterministic hash-based caching to avoid duplicate rendering.
    """

    def __init__(self, temp_dir: str = "uploads/temp"):
        self.temp_dir = temp_dir
        os.makedirs(self.temp_dir, exist_ok=True)

    def _cache_path(self, key_parts: List[str], prefix: str) -> str:
        digest = hashlib.sha256("|".join(key_parts).encode("utf-8", errors="ignore")).hexdigest()[:14]
        return os.path.join(self.temp_dir, f"{prefix}_{digest}.jpg")

    async def build_showcase_card(
        self,
        *,
        product_image_url: str,
        aspect_ratio: str = "9:16",
        brand_colors: Optional[Dict[str, str]] = None,
        headline: str = "",
        sublabel: str = "",
    ) -> Optional[str]:
        """Frames an uploaded product image cleanly inside a studio gradient showcase card without stretching."""
        w, h = _CANVAS_SIZES.get((aspect_ratio or "9:16").strip(), (1080, 1920))
        colors = brand_colors or {}
        cache_file = self._cache_path([product_image_url, aspect_ratio, colors.get("primary", ""), headline, sublabel], "mg_showcase")
        if os.path.exists(cache_file) and os.path.getsize(cache_file) > 5000:
            return "/" + cache_file.replace("\\", "/")

        prod_im = await _load_local_or_remote_image(product_image_url)
        if prod_im is None:
            return None

        c_primary = _hex_to_rgb(colors.get("primary"), (30, 27, 75))
        c_dark = (max(8, c_primary[0] // 5), max(8, c_primary[1] // 5), max(16, c_primary[2] // 4))
        c_mid = (max(18, c_primary[0] // 2), max(18, c_primary[1] // 2), max(28, c_primary[2] // 2))
        canvas = _create_gradient_backdrop(w, h, c_mid, c_dark).convert("RGBA")

        # Fit product photo inside a rounded studio card without cropping/stretching product details
        max_card_w = int(w * 0.78)
        max_card_h = int(h * 0.54)
        pw, ph = prod_im.size
        scale = min(max_card_w / max(1, pw), max_card_h / max(1, ph))
        nw, nh = max(1, int(pw * scale)), max(1, int(ph * scale))
        resized = prod_im.resize((nw, nh), Image.Resampling.LANCZOS)

        px = (w - nw) // 2
        py = int(h * 0.46) - (nh // 2)

        # Soft rounded frame mask + subtle drop shadow
        radius = 36
        shadow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        sdraw = ImageDraw.Draw(shadow)
        sdraw.rounded_rectangle([px - 6, py + 12, px + nw + 6, py + nh + 24], radius=radius, fill=(0, 0, 0, 145))
        shadow = shadow.filter(ImageFilter.GaussianBlur(radius=24))
        canvas.alpha_composite(shadow)

        mask = Image.new("L", (nw, nh), 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, nw, nh], radius=radius, fill=255)
        canvas.paste(resized, (px, py), mask)

        draw = ImageDraw.Draw(canvas)
        if headline:
            f_head = _load_font(int(min(w, h) * 0.052), bold=True)
            _draw_centered_wrapped(draw, headline[:48], int(h * 0.11), int(w * 0.84), f_head, (255, 255, 255))
        if sublabel:
            f_sub = _load_font(int(min(w, h) * 0.032), bold=False)
            _draw_centered_wrapped(draw, sublabel[:64], py + nh + 44, int(w * 0.84), f_sub, (226, 232, 240))

        canvas.convert("RGB").save(cache_file, "JPEG", quality=92, optimize=True)
        return "/" + cache_file.replace("\\", "/")

    async def build_promo_graphic(
        self,
        *,
        aspect_ratio: str = "9:16",
        brand_colors: Optional[Dict[str, str]] = None,
        headline: str,
        points: Optional[List[str]] = None,
        badge_text: Optional[str] = None,
    ) -> str:
        """Creates a crisp motion-ready kinetic typography / promotional graphic card."""
        w, h = _CANVAS_SIZES.get((aspect_ratio or "9:16").strip(), (1080, 1920))
        colors = brand_colors or {}
        pts = [p.strip() for p in (points or []) if p and p.strip()][:3]
        cache_file = self._cache_path([aspect_ratio, colors.get("primary", ""), headline, "|".join(pts), badge_text or ""], "mg_promo")
        if os.path.exists(cache_file) and os.path.getsize(cache_file) > 5000:
            return "/" + cache_file.replace("\\", "/")

        c_prim = _hex_to_rgb(colors.get("primary"), (124, 58, 237))
        c_acc = _hex_to_rgb(colors.get("accent") or colors.get("secondary"), (245, 158, 11))
        c_bg_top = (max(14, c_prim[0] // 3), max(12, c_prim[1] // 3), max(28, c_prim[2] // 2))
        c_bg_bot = (10, 12, 24)
        canvas = _create_gradient_backdrop(w, h, c_bg_top, c_bg_bot)
        draw = ImageDraw.Draw(canvas)

        y_cursor = int(h * 0.25)
        if badge_text:
            f_badge = _load_font(int(min(w, h) * 0.032), bold=True)
            b_clean = badge_text.strip()[:28].upper()
            bb = draw.textbbox((0, 0), b_clean, font=f_badge)
            bw, bh = bb[2] - bb[0] + 48, bb[3] - bb[1] + 24
            bx = (w - bw) // 2
            draw.rounded_rectangle([bx, y_cursor, bx + bw, y_cursor + bh], radius=bh // 2, fill=c_acc)
            draw.text((bx + 24, y_cursor + 10), b_clean, font=f_badge, fill=(15, 23, 42))
            y_cursor += bh + 44

        f_head = _load_font(int(min(w, h) * 0.062), bold=True)
        y_cursor = _draw_centered_wrapped(draw, headline[:56], y_cursor, int(w * 0.84), f_head, (255, 255, 255), line_spacing=16)

        if pts:
            y_cursor += 36
            f_pt = _load_font(int(min(w, h) * 0.036), bold=False)
            for pt in pts:
                card_w = int(w * 0.78)
                cx = (w - card_w) // 2
                draw.rounded_rectangle([cx, y_cursor, cx + card_w, y_cursor + 84], radius=22, fill=(30, 41, 59), outline=c_prim, width=2)
                _draw_centered_wrapped(draw, pt[:44], y_cursor + 22, int(card_w * 0.9), f_pt, (241, 245, 249))
                y_cursor += 108

        canvas.save(cache_file, "JPEG", quality=92, optimize=True)
        return "/" + cache_file.replace("\\", "/")

    async def build_brand_endcard(
        self,
        *,
        brand_name: str,
        cta_text: str,
        aspect_ratio: str = "9:16",
        logo_url: Optional[str] = None,
        brand_colors: Optional[Dict[str, str]] = None,
        tagline: Optional[str] = None,
    ) -> str:
        """Generates a crisp branded outro screen with logo/monogram, brand name, tagline, and CTA pill."""
        w, h = _CANVAS_SIZES.get((aspect_ratio or "9:16").strip(), (1080, 1920))
        colors = brand_colors or {}
        cache_file = self._cache_path([brand_name, cta_text, aspect_ratio, logo_url or "", colors.get("primary", ""), tagline or ""], "mg_endcard")
        if os.path.exists(cache_file) and os.path.getsize(cache_file) > 5000:
            return "/" + cache_file.replace("\\", "/")

        c_prim = _hex_to_rgb(colors.get("primary"), (124, 58, 237))
        c_acc = _hex_to_rgb(colors.get("accent") or colors.get("secondary"), (236, 72, 153))
        c_top = (max(16, c_prim[0] // 2), max(14, c_prim[1] // 2), max(30, c_prim[2] // 2))
        canvas = _create_gradient_backdrop(w, h, c_top, (9, 11, 22)).convert("RGBA")

        logo_im = await _load_local_or_remote_image(logo_url) if logo_url else None
        logo_y = int(h * 0.27)
        logo_box = int(min(w, h) * 0.22)

        if logo_im is not None:
            lw, lh = logo_im.size
            sc = min(logo_box / max(1, lw), logo_box / max(1, lh))
            nlw, nlh = max(1, int(lw * sc)), max(1, int(lh * sc))
            resized_logo = logo_im.resize((nlw, nlh), Image.Resampling.LANCZOS)
            lx = (w - nlw) // 2
            mask = Image.new("L", (nlw, nlh), 0)
            ImageDraw.Draw(mask).rounded_rectangle([0, 0, nlw, nlh], radius=28, fill=255)
            canvas.paste(resized_logo, (lx, logo_y), mask)
            text_y = logo_y + nlh + 52
        else:
            # Crisp monogram badge when no logo image exists
            bx = (w - logo_box) // 2
            draw_m = ImageDraw.Draw(canvas)
            draw_m.rounded_rectangle([bx, logo_y, bx + logo_box, logo_y + logo_box], radius=44, fill=c_prim)
            initials = "".join([p[0].upper() for p in re.findall(r"[A-Za-z0-9]+", brand_name or "B")[:2]]) or "B"
            f_init = _load_font(int(logo_box * 0.44), bold=True)
            ib = draw_m.textbbox((0, 0), initials, font=f_init)
            draw_m.text(((w - (ib[2] - ib[0])) // 2, logo_y + (logo_box - (ib[3] - ib[1])) // 2 - 8), initials, font=f_init, fill=(255, 255, 255))
            text_y = logo_y + logo_box + 52

        draw = ImageDraw.Draw(canvas)
        f_brand = _load_font(int(min(w, h) * 0.064), bold=True)
        text_y = _draw_centered_wrapped(draw, (brand_name or "Brand")[:40], text_y, int(w * 0.84), f_brand, (255, 255, 255), line_spacing=12)

        if tagline:
            f_tag = _load_font(int(min(w, h) * 0.034), bold=False)
            text_y = _draw_centered_wrapped(draw, tagline[:64], text_y + 16, int(w * 0.82), f_tag, (203, 213, 225))

        if cta_text:
            f_cta = _load_font(int(min(w, h) * 0.038), bold=True)
            cta_clean = cta_text.strip()[:34]
            cb = draw.textbbox((0, 0), cta_clean, font=f_cta)
            cw = min(int(w * 0.84), (cb[2] - cb[0]) + 72)
            ch = (cb[3] - cb[1]) + 36
            cx = (w - cw) // 2
            cy = min(h - int(h * 0.18), text_y + 48)
            draw.rounded_rectangle([cx, cy, cx + cw, cy + ch], radius=ch // 2, fill=c_acc)
            draw.text(((w - (cb[2] - cb[0])) // 2, cy + 16), cta_clean, font=f_cta, fill=(255, 255, 255))

        canvas.convert("RGB").save(cache_file, "JPEG", quality=92, optimize=True)
        return "/" + cache_file.replace("\\", "/")
