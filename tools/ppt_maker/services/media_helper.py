"""Helper for resolving user-uploaded media URLs/paths into PIL Images for PPT slides."""

from __future__ import annotations

import base64
import io
from pathlib import Path
from typing import List
from urllib.request import urlopen

from PIL import Image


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

            # Check local uploads path (e.g. /uploads/products/prod_xxx.jpg or http://127.0.0.1:8000/uploads/...)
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
