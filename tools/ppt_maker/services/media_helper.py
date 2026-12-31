"""Helper for resolving user-uploaded media URLs/paths AND generating crisp AI visuals for PPT slides."""

from __future__ import annotations

import asyncio
import base64
import io
import logging
from pathlib import Path
from typing import Dict, List
from urllib.request import urlopen

from PIL import Image

logger = logging.getLogger(__name__)


def load_media_images(media_urls: List[str] | None) -> List[Image.Image]:
    """Load local, data-URL, or remote images into RGB PIL Image objects."""
    if not media_urls:
        return []

    images: List[Image.Image] = []
    for raw in media_urls[:6]:
        if not raw or not isinstance(raw, str):
            continue
        url = raw.strip()
        try:
            if url.startswith("data:image/"):
                _, b64_data = url.split(",", 1)
                img = Image.open(io.BytesIO(base64.b64decode(b64_data))).convert("RGB")
                images.append(img)
                continue

            local_rel = None
            if "/uploads/" in url:
                local_rel = "uploads/" + url.split("/uploads/", 1)[1].split("?")[0]
            elif url.startswith("uploads/"):
                local_rel = url.split("?")[0]

            if local_rel:
                p = Path(local_rel)
                if p.is_file():
                    images.append(Image.open(p).convert("RGB"))
                    continue

            p_direct = Path(url.lstrip("/\\"))
            if p_direct.is_file():
                images.append(Image.open(p_direct).convert("RGB"))
                continue

            if url.startswith("http://") or url.startswith("https://"):
                with urlopen(url, timeout=8) as resp:
                    data = resp.read()
                if len(data) > 500:
                    images.append(Image.open(io.BytesIO(data)).convert("RGB"))
        except Exception:
            continue
    return images


def load_cached_slide_visuals(assets_dir: Path) -> Dict[int, Image.Image]:
    """Reload previously generated slide visuals from `deck_dir/assets/slide_*.png`."""
    visuals: Dict[int, Image.Image] = {}
    if not assets_dir.is_dir():
        return visuals
    for p in assets_dir.glob("slide_*.png"):
        try:
            slide_num = int(p.stem.split("_", 1)[1])
            visuals[slide_num] = Image.open(p).convert("RGB")
        except Exception:
            continue
    return visuals


async def _generate_single_visual(
    prompt: str,
    query: str,
    theme_mode: str,
    out_path: Path,
    cache_service,
) -> Image.Image | None:
    """Check MongoDB visual cache first; on miss generate via OpenAIProvider and cache it."""
    try:
        cached_img = await cache_service.get_cached_visual(query, theme_mode)
        if cached_img is not None:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            cached_img.save(out_path, format="PNG")
            return cached_img
    except Exception as exc:
        logger.debug("Visual cache lookup skipped: %s", exc)

    try:
        from app.ai.providers.openai_provider import OpenAIProvider

        provider = OpenAIProvider()
        res = await provider.generate_image(
            prompt=prompt,
            size="1024x1024",
            quality="low",
        )
        img: Image.Image | None = None
        b64_data = res.get("b64_json")
        if not b64_data and isinstance(res.get("images"), list) and res["images"]:
            b64_data = res["images"][0].get("b64_json")
        if b64_data:
            raw = base64.b64decode(b64_data)
            img = Image.open(io.BytesIO(raw)).convert("RGB")
        else:
            img_url = res.get("url") or res.get("image_url")
            if not img_url and isinstance(res.get("images"), list) and res["images"]:
                img_url = res["images"][0].get("url")
            if img_url:
                with urlopen(img_url, timeout=15) as resp:
                    raw = resp.read()
                if len(raw) > 500:
                    img = Image.open(io.BytesIO(raw)).convert("RGB")

        if img is not None:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            img.save(out_path, format="PNG")
            await cache_service.save_cached_visual(query, theme_mode, img)
            return img
    except Exception as exc:
        logger.warning("PPT auto visual skipped: %s", exc)
    return None


async def generate_slide_visuals_async(
    slides: list,
    presentation_type: str,
    design_theme: str,
    topic: str,
    assets_dir: Path,
    user_media_images: List[Image.Image] | None = None,
    max_ai_visuals: int = 3,
) -> Dict[int, Image.Image]:
    """
    Build a mapping `{slide_number: PIL.Image}` shared by both `.pptx` and PNG previews.
    - User-uploaded media takes priority on title / bullets / cta slides.
    - Otherwise, auto-generates crisp, text-free AI visuals for Slide 1 (cover) + up to
      `max_ai_visuals - 1` bullets/cta slides in parallel so decks look rich & modern.
    """
    visuals: Dict[int, Image.Image] = {}
    media_list = list(user_media_images or [])
    if media_list:
        idx = 0
        for slide in slides:
            if slide.layout in {"title", "bullets", "cta"}:
                visuals[slide.slide_number] = media_list[idx % len(media_list)]
                idx += 1
        return visuals

    # Auto-generate AI artwork for Cover + up to (max_ai_visuals - 1) content slides
    candidates = []
    for slide in slides:
        if slide.layout == "title":
            candidates.append(slide)
        elif slide.layout in {"bullets", "cta"} and len(candidates) < max_ai_visuals:
            candidates.append(slide)

    if not candidates:
        return visuals

    from tools.ppt_maker.services.cache_service import PPTCacheService

    cache_service = PPTCacheService()
    is_light = "light" in (design_theme or "").lower()
    theme_mode = "light" if is_light else "dark"
    style_hint = (
        "clean bright editorial photography or modern flat vector illustration, white-balanced"
        if is_light
        else "sleek modern dark-mode editorial artwork, subtle glowing accents, studio lighting"
    )
    tasks = []
    slide_nums = []
    for slide in candidates[:max_ai_visuals]:
        query = (getattr(slide, "image_query", "") or "").strip()
        if not query:
            query = f"{slide.title} related to {topic} ({presentation_type})"
        prompt = (
            f"Single cohesive editorial photograph or sleek 3D product render: {query}. "
            f"Style: {style_hint}. "
            f"Strictly ONE unified scene — no collage, no grid, no split-screen, no multiple panels, no UI mockups, no text, no letters, no labels, no watermarks."
        )
        out_path = assets_dir / f"slide_{slide.slide_number}.png"
        slide_nums.append(slide.slide_number)
        tasks.append(_generate_single_visual(prompt, query, theme_mode, out_path, cache_service))

    results = await asyncio.gather(*tasks, return_exceptions=True)
    for num, img in zip(slide_nums, results):
        if isinstance(img, Image.Image):
            visuals[num] = img

    return visuals
