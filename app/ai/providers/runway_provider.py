import os
import re
import io
import uuid
import base64
import asyncio
import inspect
import logging
from typing import Optional, Dict, Any, Callable
import httpx
from PIL import Image

from app.core.config import settings
from app.ai.providers.veo_provider import VeoError, VeoQuotaError, VeoModelError

logger = logging.getLogger(__name__)

# Non-Runway legacy model names that callers/Swagger might accidentally send
_NON_RUNWAY_PREFIXES = (
    "gpt-",
    "gpt_",
    "veo-2",
    "veo-3",
    "gemini-2",
    "gemini-1",
    "gemini-omni",
    "commercial-video",
    "mock",
    "default",
    "auto",
)

_KLING_AUTO_RATIOS = {"kling_4", "kling_4_flash", "grok_imagine_1_5_lite"}
_VEO_RUNWAY_MODELS = {"veo3.1", "veo3.1_fast", "veo3"}
_GEN4_RUNWAY_MODELS = {"gen4.5", "gen4_turbo", "gen3a_turbo"}


class RunwayVideoProvider:
    """
    Production Runway Dev API (https://api.dev.runwayml.com/v1) video provider.
    Supports text-to-video, image-to-video, async task polling, automatic rate-limit
    retries, image compression to stay under Runway's 5MB Data URI limit, and local
    MP4 caching (since Runway output CDN URLs expire after 24-48 hours).
    """

    BASE_URL = "https://api.dev.runwayml.com/v1"
    MAX_DATA_URI_BYTES = 2_800_000  # Keep raw bytes <= 2.8MB so base64 stays safely < 5MB

    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None):
        self.api_key = (
            api_key
            or getattr(settings, "RUNWAYML_API_SECRET", None)
            or os.getenv("RUNWAYML_API_SECRET", "")
        ).strip()
        self.api_version = (getattr(settings, "RUNWAY_API_VERSION", None) or "2024-11-06").strip()
        default_model = (
            getattr(settings, "RUNWAY_VIDEO_MODEL", None)
            or os.getenv("RUNWAY_VIDEO_MODEL", "gemini_omni_flash_1.2")
            or "gemini_omni_flash_1.2"
        ).strip()
        self.model = self._normalize_model(model, default_model)

    @staticmethod
    def _normalize_model(requested: Optional[str], default_model: str) -> str:
        cand = (requested or "").strip()
        if not cand:
            return default_model
        low = cand.lower()
        if any(low.startswith(p) for p in _NON_RUNWAY_PREFIXES) and not low.startswith("gpt_image"):
            return default_model
        return cand

    def _headers(self) -> Dict[str, str]:
        if not self.api_key:
            raise VeoError("RUNWAYML_API_SECRET is not configured.")
        return {
            "Authorization": f"Bearer {self.api_key}",
            "X-Runway-Version": self.api_version,
            "Content-Type": "application/json",
        }

    def _normalize_duration(self, duration_seconds: int) -> int:
        dur = int(duration_seconds or 5)
        low_model = self.model.lower()
        if low_model in _VEO_RUNWAY_MODELS:
            return min((4, 6, 8), key=lambda d: abs(d - dur))
        if low_model in _GEN4_RUNWAY_MODELS:
            return min(max(dur, 2), 10)
        if low_model.startswith("seedance"):
            return min(max(dur, 4), 15)
        # gemini_omni_flash_1.2, kling_4, kling_4_flash, etc. support 3-15s
        return min(max(dur, 3), 15)

    def _aspect_to_ratio(self, aspect_ratio: str, has_image: bool) -> str:
        ar = (aspect_ratio or "9:16").strip()
        low_model = self.model.lower()
        if has_image and low_model in _KLING_AUTO_RATIOS:
            return "auto_720p"
        if ar in ("9:16", "4:5", "720:1280", "1080:1920"):
            return "720:1280"
        if ar in ("16:9", "1280:720", "1920:1080"):
            return "1280:720"
        if ar in ("1:1", "960:960", "1080:1080"):
            return "960:960"
        return "720:1280"

    def _encode_pil_to_data_uri(self, raw_bytes: bytes) -> Optional[str]:
        try:
            with Image.open(io.BytesIO(raw_bytes)) as img:
                if img.mode in ("RGBA", "LA", "P"):
                    bg = Image.new("RGB", img.size, (255, 255, 255))
                    if img.mode == "P":
                        img = img.convert("RGBA")
                    bg.paste(img, mask=img.split()[-1] if "A" in img.mode else None)
                    img = bg
                elif img.mode != "RGB":
                    img = img.convert("RGB")

                # Cap dimensions so payload stays crisp and fast for Runway
                max_dim = 1280
                if max(img.size) > max_dim:
                    img.thumbnail((max_dim, max_dim), Image.Resampling.BILINEAR)

                quality = 85
                while quality >= 65:
                    buf = io.BytesIO()
                    img.save(buf, format="JPEG", quality=quality, optimize=True)
                    encoded = buf.getvalue()
                    if len(encoded) <= self.MAX_DATA_URI_BYTES:
                        return "data:image/jpeg;base64," + base64.b64encode(encoded).decode("utf-8")
                    quality -= 10
        except Exception as e:
            logger.warning(f"Failed to normalize image bytes for Runway: {e}")
        return None

    async def _resolve_prompt_image(self, image_url_or_path: Optional[str]) -> Optional[str]:
        if not image_url_or_path:
            return None
        val = image_url_or_path.strip()
        if not val:
            return None

        if val.startswith("data:image/"):
            if len(val) <= 4_800_000:
                return val
            try:
                raw = base64.b64decode(val.split(",", 1)[1])
                return self._encode_pil_to_data_uri(raw)
            except Exception:
                return None

        # Check local disk first (restoring from shared MongoDB media_assets if pulled onto another machine)
        clean = re.sub(r"^https?://[^/]+", "", val).lstrip("/\\") if val.startswith("http") else val.lstrip("/\\")
        if "uploads/" in val or clean.startswith("uploads"):
            from app.services.media_store import restore_media_from_db
            await restore_media_from_db(val)
        candidates = [val, clean, os.path.join("uploads", os.path.basename(clean))]
        local_file = next((c for c in candidates if c and os.path.isfile(c)), None)
        if local_file:
            try:
                with open(local_file, "rb") as f:
                    return self._encode_pil_to_data_uri(f.read())
            except Exception as e:
                logger.warning(f"Could not read local image {local_file}: {e}")
                return None

        # Remote URL: fetch and convert to JPEG Data URI so Runway never fails on 3XX redirects or blocked hosts
        if val.startswith(("http://", "https://")) and "localhost" not in val and "127.0.0.1" not in val:
            try:
                async with httpx.AsyncClient(timeout=20.0) as client:
                    res = await client.get(val, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0"})
                    if res.status_code == 200 and len(res.content) > 500:
                        encoded = self._encode_pil_to_data_uri(res.content)
                        if encoded:
                            return encoded
            except Exception as e:
                logger.warning(f"Remote image fetch failed for Runway ({val}): {e}")
            return val if val.startswith("https://") else None

        return None

    async def _post_with_retry(self, endpoint: str, payload: Dict[str, Any]) -> httpx.Response:
        max_attempts = 3
        for attempt in range(max_attempts):
            async with httpx.AsyncClient(timeout=40.0) as client:
                res = await client.post(endpoint, json=payload, headers=self._headers())
            if res.status_code == 429 and attempt < max_attempts - 1:
                retry_after = float(res.headers.get("Retry-After", 6) or 6)
                wait_s = min(max(retry_after, 4.0), 12.0)
                logger.warning(f"Runway returned 429; retrying in {wait_s}s (attempt {attempt + 1}/{max_attempts})")
                await asyncio.sleep(wait_s)
                continue
            return res
        return res

    async def start_video_generation(
        self,
        prompt: str,
        image_url_or_path: Optional[str] = None,
        duration_seconds: int = 5,
        aspect_ratio: str = "9:16",
        negative_prompt: Optional[str] = None,
    ) -> Dict[str, Any]:
        dur = self._normalize_duration(min(int(duration_seconds or 5), 8))
        img_uri = await self._resolve_prompt_image(image_url_or_path)

        clean_prompt = (prompt or "Cinematic commercial product showcase").strip()
        if negative_prompt:
            clean_prompt = f"{clean_prompt}. Avoid: {negative_prompt}".strip()
        clean_prompt = clean_prompt[:1000]

        async def _submit_runway(model_name: str, use_dur: int, use_img_uri: Optional[str]):
            use_dur = max(4, min(use_dur, 10))
            if use_img_uri:
                ep = f"{self.BASE_URL}/image_to_video"
                r_val = self._aspect_to_ratio(aspect_ratio, has_image=True)
                pl: Dict[str, Any] = {
                    "model": model_name,
                    "promptImage": use_img_uri,
                    "promptText": clean_prompt,
                    "ratio": r_val,
                    "duration": use_dur,
                }
                resp = await self._post_with_retry(ep, pl)
                if resp.status_code == 400 and r_val == "960:960":
                    pl["ratio"] = "720:1280"
                    resp = await self._post_with_retry(ep, pl)
                return resp, ep, model_name
            else:
                ep = f"{self.BASE_URL}/text_to_video"
                r_val = self._aspect_to_ratio(aspect_ratio, has_image=False)
                pl = {
                    "model": model_name,
                    "promptText": clean_prompt,
                    "ratio": r_val,
                    "duration": use_dur,
                }
                resp = await self._post_with_retry(ep, pl)
                if resp.status_code == 400 and r_val == "960:960":
                    pl["ratio"] = "720:1280"
                    resp = await self._post_with_retry(ep, pl)
                return resp, ep, model_name

        active_model = self.model
        res, endpoint, used_model = await _submit_runway(active_model, dur, img_uri)

        # If image_to_video rejected the image input (not a credit error), fall back to text_to_video
        if res.status_code == 400 and img_uri and "credit" not in res.text.lower():
            logger.warning(f"Runway image_to_video rejected input ({res.text}); falling back to text_to_video")
            img_uri = None
            res, endpoint, used_model = await _submit_runway(active_model, dur, None)

        # If rejected due to credit limit at higher duration/model, try shortest 5s clip on lightweight model once
        if res.status_code == 400 and "credit" in res.text.lower() and (dur > 5 or active_model != "gen4_turbo"):
            for alt_model in ("kling_4_flash", "gen4_turbo"):
                res_alt, ep_alt, m_alt = await _submit_runway(alt_model, 5, img_uri)
                if res_alt.status_code in (200, 201):
                    res, endpoint, used_model = res_alt, ep_alt, m_alt
                    dur = 5
                    break

        if res.status_code == 429 or (res.status_code == 400 and "credit" in res.text.lower()):
            raise VeoQuotaError(f"Runway credit/quota limit ({res.status_code}): {res.text}")
        if res.status_code == 404:
            raise VeoModelError(f"Runway model/endpoint error (404): {res.text}")
        if res.status_code not in (200, 201):
            raise VeoError(f"Runway API error ({res.status_code}): {res.text}")

        data = res.json()
        task_id = data.get("id")
        if not task_id:
            raise VeoError(f"Runway did not return a task id: {data}")

        logger.info(f"Runway task started: id={task_id}, model={used_model}, endpoint={endpoint}, duration={dur}s")
        return {"success": True, "operation_name": task_id, "model": used_model}

    async def poll_operation(
        self,
        operation_name: str,
        max_wait_seconds: int = 240,
        poll_interval: int = 2,
        on_progress: Optional[Callable] = None,
        output_dir: str = os.path.join("uploads", "temp"),
    ) -> str:
        elapsed = 0
        task_url = f"{self.BASE_URL}/tasks/{operation_name}"

        while elapsed < max_wait_seconds:
            async with httpx.AsyncClient(timeout=20.0) as client:
                res = await client.get(task_url, headers=self._headers())

            if res.status_code == 429:
                await asyncio.sleep(poll_interval)
                elapsed += poll_interval
                continue
            if res.status_code != 200:
                raise VeoError(f"Runway poll error ({res.status_code}): {res.text}")

            data = res.json()
            status = (data.get("status") or "").upper()

            if on_progress:
                raw_prog = float(data.get("progress") or 0)
                pct = min(82, 65 + int(raw_prog * 15))
                res_prog = on_progress(pct, f"Runway AI rendering video ({status.lower()})...")
                if inspect.isawaitable(res_prog):
                    await res_prog

            if status == "SUCCEEDED":
                outputs = data.get("output") or []
                if not outputs:
                    raise VeoError("Runway task succeeded but output URL is empty.")
                return await self._download_local_mp4(outputs[0], operation_name, out_dir=output_dir)

            if status in ("FAILED", "CANCELLED"):
                err = data.get("failure") or data.get("failureCode") or "Runway generation failed"
                raise VeoError(err)

            await asyncio.sleep(poll_interval)
            elapsed += poll_interval

        raise VeoError(f"Runway task {operation_name} timed out after {max_wait_seconds}s")

    async def _download_local_asset(
        self,
        remote_url: str,
        task_id: str,
        out_dir: str,
        ext: str = ".mp4",
        prefix: str = "runway",
    ) -> str:
        os.makedirs(out_dir, exist_ok=True)
        local_path = os.path.join(out_dir, f"{prefix}_{task_id}_{uuid.uuid4().hex[:6]}{ext}")
        async with httpx.AsyncClient(timeout=90.0) as client:
            res = await client.get(remote_url, follow_redirects=True)
            if res.status_code != 200 or len(res.content) < 1000:
                return remote_url
            with open(local_path, "wb") as f:
                f.write(res.content)
        return "/" + local_path.replace("\\", "/").lstrip("/")

    async def _download_local_mp4(
        self,
        remote_url: str,
        task_id: str,
        out_dir: str = os.path.join("uploads", "temp"),
    ) -> str:
        return await self._download_local_asset(remote_url, task_id, out_dir=out_dir, ext=".mp4", prefix="runway")

    async def generate_video(
        self,
        prompt: str = "",
        image_url: Optional[str] = None,
        duration: int = 5,
        aspect_ratio: str = "9:16",
    ) -> Dict[str, Any]:
        sub = await self.start_video_generation(
            prompt=prompt,
            image_url_or_path=image_url,
            duration_seconds=duration,
            aspect_ratio=aspect_ratio,
        )
        local_mp4 = await self.poll_operation(
            sub["operation_name"],
            output_dir=os.path.join("uploads", "reels"),
        )
        return {
            "video_url": local_mp4,
            "public_url": settings.get_public_url(local_mp4),
            "relative_url": local_mp4,
            "task_id": sub["operation_name"],
            "model": sub["model"],
        }

    async def generate_image(
        self,
        prompt: str,
        aspect_ratio: str = "1:1",
        quality: str = "medium",
        out_dir: str = os.path.join("uploads", "festivals"),
        image_model: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Generates a bespoke image via Runway /v1/text_to_image and saves locally."""
        img_model = (image_model or getattr(settings, "RUNWAY_IMAGE_MODEL", None) or "gen4_image_turbo").strip()
        ratio_map = {
            "1:1": "1024:1024",
            "9:16": "720:1280",
            "16:9": "1280:720",
            "4:5": "1080:1440",
        }
        ratio = ratio_map.get((aspect_ratio or "1:1").strip(), "1024:1024")
        payload = {
            "model": img_model,
            "promptText": (prompt or "Festive Indian celebration commercial photography").strip()[:4000],
            "ratio": ratio,
            "quality": quality if quality in ("low", "medium", "high") else "medium",
            "outputFormat": "jpeg",
        }
        res = await self._post_with_retry(f"{self.BASE_URL}/text_to_image", payload)
        if res.status_code == 429:
            raise VeoQuotaError(f"Runway rate/quota limit (429): {res.text}")
        if res.status_code not in (200, 201):
            raise VeoError(f"Runway image API error ({res.status_code}): {res.text}")

        task_id = res.json().get("id")
        if not task_id:
            raise VeoError(f"Runway text_to_image did not return a task id: {res.text}")

        elapsed = 0
        task_url = f"{self.BASE_URL}/tasks/{task_id}"
        while elapsed < 120:
            async with httpx.AsyncClient(timeout=20.0) as client:
                poll_res = await client.get(task_url, headers=self._headers())
            if poll_res.status_code == 429:
                await asyncio.sleep(3)
                elapsed += 3
                continue
            if poll_res.status_code != 200:
                raise VeoError(f"Runway image poll error ({poll_res.status_code}): {poll_res.text}")
            pdata = poll_res.json()
            status = (pdata.get("status") or "").upper()
            if status == "SUCCEEDED":
                outputs = pdata.get("output") or []
                if not outputs:
                    raise VeoError("Runway image task succeeded without output")
                local_img = await self._download_local_asset(outputs[0], task_id, out_dir=out_dir, ext=".jpg", prefix="runway_img")
                return {"image_url": local_img, "task_id": task_id, "model": img_model}
            if status in ("FAILED", "CANCELLED"):
                raise VeoError(pdata.get("failure") or pdata.get("failureCode") or "Runway image generation failed")
            await asyncio.sleep(3)
            elapsed += 3

        raise VeoError(f"Runway image task {task_id} timed out")

    # VideoProvider ABC compatibility methods
    async def get_status(self, job_id: str) -> dict:
        async with httpx.AsyncClient(timeout=20.0) as client:
            res = await client.get(f"{self.BASE_URL}/tasks/{job_id}", headers=self._headers())
        if res.status_code != 200:
            return {"status": "error", "progress": 0}
        data = res.json()
        return {
            "status": (data.get("status") or "").lower(),
            "progress": int(float(data.get("progress") or 0) * 100),
            "output": data.get("output"),
        }

    async def get_result(self, job_id: str) -> str:
        local_mp4 = await self.poll_operation(job_id, output_dir=os.path.join("uploads", "reels"))
        return local_mp4
