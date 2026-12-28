import asyncio
import base64
import logging
import os
import subprocess
import uuid
from typing import Any, Dict, Optional

import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)


class LipSyncEngine:
    """
    Modular AI Lip-Sync Engine for HUMAN_SPEAKING scenes.

    Supports dedicated audio-driven video lip-sync providers:
      - fal.ai (`FAL_KEY`, default `fal-ai/sync-lipsync/v2`)
      - Sync Labs (`SYNC_API_KEY`, default `lipsync-2`)

    Strict integrity guarantee:
      NEVER reports `lip_synced=True` unless a dedicated lip-sync provider actually
      processed the scene video + timed audio and returned a valid MP4 clip.
    """

    def __init__(self):
        self.pref = (getattr(settings, "LIPSYNC_PROVIDER", "auto") or "auto").strip().lower()
        self.fal_key = (getattr(settings, "FAL_KEY", None) or os.getenv("FAL_KEY", "")).strip()
        self.fal_model = (getattr(settings, "FAL_LIPSYNC_MODEL", None) or "fal-ai/sync-lipsync/v2").strip()
        self.sync_key = (getattr(settings, "SYNC_API_KEY", None) or os.getenv("SYNC_API_KEY", "")).strip()
        self.sync_model = (getattr(settings, "SYNC_LABS_MODEL", None) or "lipsync-2").strip()
        self.temp_dir = os.path.join("uploads", "temp")
        os.makedirs(self.temp_dir, exist_ok=True)

    def get_active_provider(self) -> Optional[str]:
        if self.pref == "none":
            return None
        if self.pref == "fal":
            return "fal" if self.fal_key else None
        if self.pref == "sync_labs":
            return "sync_labs" if self.sync_key else None
        if self.fal_key:
            return "fal"
        if self.sync_key:
            return "sync_labs"
        return None

    async def _prepare_timed_audio(
        self,
        audio_path: str,
        scene_duration: float,
        actual_audio_duration: Optional[float] = None,
        lead_in_sec: float = 0.12,
    ) -> tuple[str, float]:
        """
        Aligns scene dialogue inside [lead_in_sec, scene_duration] using the exact same
        gentle tempo fitting as VideoComposer so mouth movement and final voice match 1:1.
        """
        loc = str(audio_path).lstrip("/\\")
        if not os.path.isfile(loc):
            return loc, 0.0
        sc_dur = max(1.5, float(scene_duration or 4.0))
        act_dur = float(actual_audio_duration or 0.0)
        # Skip lead-in delay if dialogue already fills nearly the entire scene
        eff_lead = lead_in_sec if (act_dur <= 0 or act_dur <= sc_dur - lead_in_sec - 0.1) else 0.0
        eff_dur = max(1.0, sc_dur - eff_lead)
        fit_tempo = 1.0
        if act_dur > eff_dur and eff_dur > 1.2:
            fit_tempo = min(1.12, max(1.0, act_dur / max(1.0, eff_dur - 0.05)))
        tempo_part = f"atempo={fit_tempo:.3f}," if fit_tempo > 1.02 else ""
        try:
            import imageio_ffmpeg
            ff = imageio_ffmpeg.get_ffmpeg_exe()
            out_wav = os.path.join(self.temp_dir, f"ls_timed_{uuid.uuid4().hex[:8]}.mp3")
            delay_ms = max(0, int(round(eff_lead * 1000)))
            af = (
                f"aresample=44100,aformat=sample_fmts=fltp:channel_layouts=mono,"
                f"{tempo_part}adelay={delay_ms},apad=whole_dur={sc_dur:.2f},atrim=0:{sc_dur:.2f}"
            )
            proc = await asyncio.to_thread(
                lambda: subprocess.run(
                    [ff, "-y", "-i", loc, "-af", af, "-c:a", "libmp3lame", "-b:a", "128k", out_wav],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=20,
                )
            )
            if proc.returncode == 0 and os.path.isfile(out_wav) and os.path.getsize(out_wav) > 500:
                return out_wav, eff_lead
        except Exception as err:
            logger.debug(f"LipSync timed audio prep skipped: {err}")
        return loc, 0.0

    @staticmethod
    def _to_public_or_data_uri(asset_path: str, mime: str) -> str:
        if asset_path.startswith(("http://", "https://", "data:")):
            return asset_path
        clean = "/" + asset_path.replace("\\", "/").lstrip("/")
        pub = settings.get_public_url(clean)
        if pub.startswith("https://") and "localhost" not in pub and "127.0.0.1" not in pub:
            return pub
        loc = clean.lstrip("/")
        if os.path.isfile(loc) and os.path.getsize(loc) <= 12_000_000:
            with open(loc, "rb") as f:
                return f"data:{mime};base64," + base64.b64encode(f.read()).decode("utf-8")
        return pub

    async def _download_mp4(self, url: str, prefix: str = "lipsync") -> str:
        out_path = os.path.join(self.temp_dir, f"{prefix}_{uuid.uuid4().hex[:8]}.mp4")
        async with httpx.AsyncClient(timeout=120.0) as client:
            res = await client.get(url, follow_redirects=True)
            res.raise_for_status()
            if len(res.content) < 5000:
                raise RuntimeError("Downloaded lip-sync clip is empty or corrupted")
            with open(out_path, "wb") as f:
                f.write(res.content)
        return "/" + out_path.replace("\\", "/")

    async def _run_fal_lipsync(self, video_uri: str, audio_uri: str) -> str:
        headers = {"Authorization": f"Key {self.fal_key}", "Content-Type": "application/json"}
        submit_url = f"https://queue.fal.run/{self.fal_model}"
        payload = {
            "video_url": video_uri,
            "audio_url": audio_uri,
            "sync_mode": "silence",
        }
        async with httpx.AsyncClient(timeout=45.0) as client:
            res = await client.post(submit_url, json=payload, headers=headers)
        if res.status_code not in (200, 201):
            raise RuntimeError(f"fal.ai lip-sync submit failed ({res.status_code}): {res.text[:240]}")

        data = res.json()
        # Synchronous or queued response handling
        direct_vid = (data.get("video") or {}).get("url")
        if direct_vid:
            return await self._download_mp4(direct_vid, prefix="fal_ls")

        status_url = data.get("status_url")
        response_url = data.get("response_url")
        if not status_url:
            raise RuntimeError(f"fal.ai lip-sync missing status_url: {data}")

        for _ in range(90):
            await asyncio.sleep(2)
            async with httpx.AsyncClient(timeout=20.0) as client:
                sres = await client.get(status_url, headers=headers)
            if sres.status_code != 200:
                continue
            sdata = sres.json()
            st = (sdata.get("status") or "").upper()
            if st == "COMPLETED":
                target_url = response_url or status_url.replace("/status", "")
                async with httpx.AsyncClient(timeout=30.0) as client:
                    rres = await client.get(target_url, headers=headers)
                rres.raise_for_status()
                out_vid = (rres.json().get("video") or {}).get("url")
                if not out_vid:
                    raise RuntimeError("fal.ai lip-sync completed without video URL")
                return await self._download_mp4(out_vid, prefix="fal_ls")
            if st in ("FAILED", "ERROR", "CANCELLED"):
                raise RuntimeError(f"fal.ai lip-sync failed: {sdata}")
        raise RuntimeError("fal.ai lip-sync timed out after 180s")

    async def _run_sync_labs(self, video_uri: str, audio_uri: str) -> str:
        headers = {"x-api-key": self.sync_key, "Content-Type": "application/json"}
        payload = {
            "model": self.sync_model,
            "input": [
                {"type": "video", "url": video_uri},
                {"type": "audio", "url": audio_uri},
            ],
            "options": {"sync_mode": "silence"},
        }
        async with httpx.AsyncClient(timeout=45.0) as client:
            res = await client.post("https://api.sync.so/v2/generate", json=payload, headers=headers)
        if res.status_code not in (200, 201):
            raise RuntimeError(f"Sync Labs submit failed ({res.status_code}): {res.text[:240]}")

        job_id = res.json().get("id")
        if not job_id:
            raise RuntimeError(f"Sync Labs did not return job id: {res.text[:200]}")

        poll_url = f"https://api.sync.so/v2/generate/{job_id}"
        for _ in range(90):
            await asyncio.sleep(2)
            async with httpx.AsyncClient(timeout=20.0) as client:
                pres = await client.get(poll_url, headers=headers)
            if pres.status_code != 200:
                continue
            pdata = pres.json()
            st = (pdata.get("status") or "").upper()
            if st == "COMPLETED":
                out_vid = pdata.get("outputUrl") or pdata.get("output_url")
                if not out_vid:
                    raise RuntimeError("Sync Labs completed without outputUrl")
                return await self._download_mp4(out_vid, prefix="synclabs")
            if st in ("FAILED", "REJECTED", "CANCELLED"):
                raise RuntimeError(f"Sync Labs failed: {pdata}")
        raise RuntimeError("Sync Labs lip-sync timed out after 180s")

    async def sync_scene_clip(
        self,
        *,
        video_path: str,
        audio_path: str,
        scene_duration: float,
        actual_audio_duration: Optional[float] = None,
        speaker_id: str = "char_1",
    ) -> Dict[str, Any]:
        """
        Synchronizes mouth movement in `video_path` with `audio_path`.
        Always returns honest status; never claims success without an actual lip-synced MP4.
        """
        provider_order = []
        primary = self.get_active_provider()
        if primary == "fal":
            provider_order.append("fal")
            if self.sync_key:
                provider_order.append("sync_labs")
        elif primary == "sync_labs":
            provider_order.append("sync_labs")
            if self.fal_key:
                provider_order.append("fal")

        if not provider_order:
            return {
                "lip_synced": False,
                "status": "provider_not_configured",
                "provider": None,
                "speaker_id": speaker_id,
                "video_url": video_path,
                "lipsync_offset_sec": 0.0,
                "error": "No dedicated lip-sync provider key configured (FAL_KEY or SYNC_API_KEY).",
            }

        timed_audio, synced_offset = await self._prepare_timed_audio(
            audio_path,
            scene_duration=scene_duration,
            actual_audio_duration=actual_audio_duration,
        )
        cleanup_timed = timed_audio != str(audio_path).lstrip("/\\")
        last_err: Optional[str] = None

        try:
            vid_uri = self._to_public_or_data_uri(video_path, "video/mp4")
            aud_uri = self._to_public_or_data_uri(timed_audio, "audio/mpeg")

            for prov in provider_order:
                for attempt in range(2):
                    try:
                        if prov == "fal":
                            out_mp4 = await self._run_fal_lipsync(vid_uri, aud_uri)
                        else:
                            out_mp4 = await self._run_sync_labs(vid_uri, aud_uri)
                        return {
                            "lip_synced": True,
                            "status": "synchronized",
                            "provider": prov,
                            "speaker_id": speaker_id,
                            "video_url": out_mp4,
                            "lipsync_offset_sec": synced_offset,
                            "error": None,
                        }
                    except Exception as err:
                        last_err = f"{prov} attempt {attempt + 1}: {err}"
                        logger.warning(f"LipSync failed ({last_err})")
                        if attempt == 0:
                            await asyncio.sleep(1.5)
        finally:
            if cleanup_timed and os.path.isfile(timed_audio):
                try:
                    os.remove(timed_audio)
                except Exception:
                    pass

        return {
            "lip_synced": False,
            "status": "failed",
            "provider": provider_order[0],
            "speaker_id": speaker_id,
            "video_url": video_path,
            "error": last_err or "Lip-sync synchronization failed.",
        }
