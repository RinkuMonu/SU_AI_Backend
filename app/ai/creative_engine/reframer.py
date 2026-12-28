import io
import logging
import os
import uuid
from typing import Dict, Optional, Tuple
import httpx
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageOps

from app.core.config import settings

_log = logging.getLogger(__name__)

_TARGET_DIMENSIONS: Dict[str, Tuple[int, int]] = {
    "1:1": (1080, 1080),
    "4:5": (1080, 1350),
    "9:16": (900, 1600),
    "16:9": (1280, 720),
}


def _find_saliency_box(im: Image.Image) -> Tuple[float, float, float, float]:
    """
    Fast (<15ms) edge-density saliency estimator returning normalized active content bbox (x0, y0, x1, y1).
    Helps crop cleanly when outer strips are plain backdrop, or preserve full frame when text/subject spans wide.
    """
    small = im.convert("L").resize((64, 64), Image.Resampling.BILINEAR)
    edges = small.filter(ImageFilter.FIND_EDGES)
    px = list(edges.getdata())
    # Ignore outermost 1px border artifact from FIND_EDGES
    row_energy = []
    col_energy = [0.0] * 64
    total_energy = 0.0
    for y in range(1, 63):
        r_sum = 0.0
        row_offset = y * 64
        for x in range(1, 63):
            v = float(px[row_offset + x])
            if v > 18.0:
                r_sum += v
                col_energy[x] += v
                total_energy += v
        row_energy.append((y, r_sum))

    if total_energy <= 1.0:
        return (0.1, 0.1, 0.9, 0.9)

    col_thresh = (total_energy / 62.0) * 0.18
    row_thresh = (total_energy / 62.0) * 0.18
    active_xs = [x for x in range(1, 63) if col_energy[x] >= col_thresh]
    active_ys = [y for y, s in row_energy if s >= row_thresh]

    x0 = (min(active_xs) / 64.0) if active_xs else 0.1
    x1 = ((max(active_xs) + 1) / 64.0) if active_xs else 0.9
    y0 = (min(active_ys) / 64.0) if active_ys else 0.1
    y1 = ((max(active_ys) + 1) / 64.0) if active_ys else 0.9
    return (max(0.0, x0 - 0.04), max(0.0, y0 - 0.04), min(1.0, x1 + 0.04), min(1.0, y1 + 0.04))


def _feathered_overlay_mask(w: int, h: int, feather_x: int, feather_y: int) -> Image.Image:
    """Builds a smooth 2D alpha mask fading only the padded borders so the subject blends into the ambient canvas."""
    alpha_x = Image.new("L", (w, 1), 255)
    if feather_x > 1:
        px_x = alpha_x.load()
        for x in range(w):
            if x < feather_x:
                px_x[x, 0] = int(255 * (x / feather_x) ** 0.75)
            elif x >= w - feather_x:
                px_x[x, 0] = int(255 * ((w - 1 - x) / feather_x) ** 0.75)
    mask_x = alpha_x.resize((w, h), Image.Resampling.NEAREST)

    if feather_y > 1:
        alpha_y = Image.new("L", (1, h), 255)
        px_y = alpha_y.load()
        for y in range(h):
            if y < feather_y:
                px_y[0, y] = int(255 * (y / feather_y) ** 0.75)
            elif y >= h - feather_y:
                px_y[0, y] = int(255 * ((h - 1 - y) / feather_y) ** 0.75)
        mask_y = alpha_y.resize((w, h), Image.Resampling.NEAREST)
        # Combine per-pixel min smoothly via ImageChops.darker
        from PIL import ImageChops
        return ImageChops.darker(mask_x, mask_y)

    return mask_x


async def _load_source_image(image_url: str) -> Optional[Image.Image]:
    if not image_url or not isinstance(image_url, str):
        return None
    ref = image_url.strip()

    if "uploads/" in ref:
        rel_part = ref.split("uploads/", 1)[-1].split("?")[0]
        local_path = os.path.join(os.getcwd(), "uploads", rel_part)
        if not os.path.exists(local_path):
            try:
                from app.services.media_store import restore_media_from_db
                await restore_media_from_db(rel_part)
            except Exception:
                pass
        if os.path.exists(local_path):
            with Image.open(local_path) as im:
                return im.convert("RGB")

    if ref.startswith("http://") or ref.startswith("https://"):
        headers = {"User-Agent": "Mozilla/5.0"}
        async with httpx.AsyncClient(timeout=6.0, headers=headers) as client:
            res = await client.get(ref, follow_redirects=True)
            if res.status_code == 200 and len(res.content) > 500:
                with Image.open(io.BytesIO(res.content)) as im:
                    return im.convert("RGB")

    return None


class AspectRatioReframer:
    """Instant (<1s) smart layout adapter across 1:1, 9:16, 16:9, and 4:5 with zero credit cost."""

    async def reframe(
        self,
        *,
        image_url: str,
        target_aspect_ratio: str,
    ) -> Dict[str, str]:
        ar = (target_aspect_ratio or "1:1").strip()
        if ar not in _TARGET_DIMENSIONS:
            ar = "1:1"
        target_w, target_h = _TARGET_DIMENSIONS[ar]

        src = await _load_source_image(image_url)
        if src is None:
            raise ValueError("Source post image could not be loaded for reframing.")

        src_w, src_h = src.size
        src_ratio = src_w / max(1, src_h)
        dst_ratio = target_w / target_h

        # Fast-path if already practically the same ratio
        if abs(src_ratio - dst_ratio) / dst_ratio < 0.03:
            out_img = src.resize((target_w, target_h), Image.Resampling.LANCZOS)
            mode_used = "exact_resize"
        else:
            x0, y0, x1, y1 = _find_saliency_box(src)
            active_w_frac = max(0.25, x1 - x0)
            active_h_frac = max(0.25, y1 - y0)

            # Check if a saliency-centered crop fits the active region cleanly without slicing text/hero
            if src_ratio > dst_ratio:
                # Source wider than target -> crop width = src_h * dst_ratio
                crop_w_frac = dst_ratio / src_ratio
                can_smart_crop = active_w_frac <= crop_w_frac * 1.05
            else:
                # Source taller than target -> crop height = src_w / dst_ratio
                crop_h_frac = src_ratio / dst_ratio
                can_smart_crop = active_h_frac <= crop_h_frac * 1.05

            if can_smart_crop:
                center_x = (x0 + x1) / 2.0
                center_y = (y0 + y1) / 2.0
                out_img = ImageOps.fit(
                    src,
                    (target_w, target_h),
                    method=Image.Resampling.LANCZOS,
                    centering=(min(0.85, max(0.15, center_x)), min(0.85, max(0.15, center_y))),
                )
                mode_used = "smart_focal_crop"
            else:
                # Seamless studio canvas extension so headline, price badge, hero & CTA remain 100% unclipped
                bg = ImageOps.fit(src, (target_w, target_h), method=Image.Resampling.BILINEAR)
                bg = bg.filter(ImageFilter.GaussianBlur(radius=46))
                bg = ImageEnhance.Brightness(bg).enhance(0.88)
                bg = ImageEnhance.Color(bg).enhance(1.06)

                # Fit complete source inside target dimensions
                scale = min(target_w / src_w, target_h / src_h)
                fg_w = max(1, int(round(src_w * scale)))
                fg_h = max(1, int(round(src_h * scale)))
                fg = src.resize((fg_w, fg_h), Image.Resampling.LANCZOS)

                # Feather only along the dimension that expands into ambient canvas
                pad_x = target_w - fg_w
                pad_y = target_h - fg_h
                feather_x = min(36, max(12, int(fg_w * 0.05))) if pad_x > 16 else 0
                feather_y = min(36, max(12, int(fg_h * 0.05))) if pad_y > 16 else 0
                mask = _feathered_overlay_mask(fg_w, fg_h, feather_x=feather_x, feather_y=feather_y)

                paste_x = (target_w - fg_w) // 2
                paste_y = (target_h - fg_h) // 2
                out_img = bg.copy()
                out_img.paste(fg, (paste_x, paste_y), mask)
                mode_used = "ambient_studio_reframe"

        temp_dir = os.path.join(os.getcwd(), "uploads", "temp")
        os.makedirs(temp_dir, exist_ok=True)
        filename = f"reframe_{ar.replace(':', 'x')}_{uuid.uuid4().hex[:10]}.jpg"
        local_path = os.path.join(temp_dir, filename)
        out_img.convert("RGB").save(local_path, "JPEG", quality=92, optimize=True)

        try:
            from app.services.media_store import save_file_to_db
            await save_file_to_db(local_path, content_type="image/jpeg")
        except Exception:
            pass

        public_url = settings.get_public_url(f"/uploads/temp/{filename}")
        return {
            "image_url": public_url,
            "media_url": public_url,
            "aspect_ratio": ar,
            "mode": mode_used,
        }
