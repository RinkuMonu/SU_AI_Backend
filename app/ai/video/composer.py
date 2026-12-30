import os
import re
import uuid
import logging
import asyncio
import httpx
import subprocess
from typing import List, Dict, Any, Optional
from PIL import Image, ImageEnhance

from app.core.config import settings

try:
    import imageio_ffmpeg
    HAS_FFMPEG = True
except ImportError:
    HAS_FFMPEG = False

logger = logging.getLogger(__name__)


class VideoComposer:
    def __init__(self):
        self.output_dir = "uploads/reels"
        self.temp_dir = "uploads/temp"
        os.makedirs(self.output_dir, exist_ok=True)
        os.makedirs(self.temp_dir, exist_ok=True)
        
        # Check available BGM tracks
        self.bgm_path = None
        for candidate in ["assets/music/cinematic.mp3", "assets/music/bgm.mp3", "assets/music/bgm.ogg"]:
            if os.path.exists(candidate) and os.path.getsize(candidate) > 10000:
                self.bgm_path = candidate
                break

    def _format_ass_time(self, seconds: float) -> str:
        h = int(seconds // 3600)
        m = int((seconds % 3600) // 60)
        s = int(seconds % 60)
        cs = int(round((seconds - int(seconds)) * 100))
        if cs >= 100:
            cs = 99
        return f"{h}:{m:02d}:{s:02d}.{cs:02d}"

    def _clean_text(self, text: str) -> str:
        if not text:
            return ""
        cleaned = text.replace("{", "").replace("}", "").replace("\\", " ")
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        return cleaned

    def _wrap_text(self, text: str, max_chars: int = 32) -> str:
        words = self._clean_text(text).split()
        lines = []
        cur_line = []
        cur_len = 0
        for w in words:
            if cur_len + len(w) + 1 > max_chars and cur_line:
                lines.append(" ".join(cur_line))
                cur_line = [w]
                cur_len = len(w)
            else:
                cur_line.append(w)
                cur_len += len(w) + 1
        if cur_line:
            lines.append(" ".join(cur_line))
        return "\\N".join(lines)

    def _hex_to_ass(self, hex_val: Optional[str], default: str = "&H00FFFFFF") -> str:
        if not hex_val or not isinstance(hex_val, str):
            return default
        h = hex_val.strip().lstrip("#")
        if len(h) == 3:
            h = f"{h[0]*2}{h[1]*2}{h[2]*2}"
        if len(h) == 6:
            r = h[0:2]
            g = h[2:4]
            b = h[4:6]
            return f"&H00{b}{g}{r}".upper()
        return default

    def _generate_ass(
        self,
        script: Any,
        output_path: str,
        brand_colors: Dict[str, str] = None,
        font_family: str = None,
        target_w: int = 720,
        target_h: int = 1280,
    ) -> str:
        scenes = script.scenes if hasattr(script, "scenes") else script.get("scenes", [])
        total_duration = script.duration_seconds if hasattr(script, "duration_seconds") else script.get("duration_seconds", 15)
        hook_text = getattr(script, "hook", "") or (script.get("hook", "") if isinstance(script, dict) else "")
        hook_head = getattr(script, "hook_headline", "") or (script.get("hook_headline", "") if isinstance(script, dict) else "")
        cta_text = getattr(script, "cta", "") or (script.get("cta", "") if isinstance(script, dict) else "")

        brand_colors = brand_colors or {}
        primary_ass = self._hex_to_ass(brand_colors.get("primary"), "&H0000FFFF")
        accent_ass = self._hex_to_ass(brand_colors.get("accent") or brand_colors.get("secondary"), "&H0000FFFF")
        font_name = font_family or "Arial"

        # Adapt typography & vertical safe zones cleanly across 9:16, 4:5, 1:1, and 16:9
        if target_w > target_h:  # 16:9 landscape
            font_top, font_title, font_voice, font_cta = 24, 30, 26, 28
            m_top, m_title, m_voice, m_cta = 36, 92, 95, 42
            title_chars, voice_chars = 44, 52
        elif target_w == target_h:  # 1:1 square
            font_top, font_title, font_voice, font_cta = 28, 36, 30, 34
            m_top, m_title, m_voice, m_cta = 64, 136, 135, 72
            title_chars, voice_chars = 34, 42
        else:  # 9:16 / 4:5 portrait
            scale_y = target_h / 1280.0
            scale_w = target_w / 720.0
            font_top = int(round(24 * scale_w))
            font_title = int(round(32 * scale_w))
            font_voice = int(round(26 * scale_w))
            font_cta = int(round(30 * scale_w))
            m_top = int(round(100 * scale_y))
            m_title = int(round(180 * scale_y))
            m_voice = int(round(300 * scale_y))
            m_cta = int(round(240 * scale_y))
            title_chars, voice_chars = 28, 36

        ass_lines = [
            "[Script Info]",
            "ScriptType: v4.00+",
            f"PlayResX: {target_w}",
            f"PlayResY: {target_h}",
            "",
            "[V4+ Styles]",
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
            f"Style: TopHook, {font_name}, {font_top}, {primary_ass}, &H000000FF, &H00000000, &H90000000, 1, 0, 0, 0, 100, 100, 1, 0, 3, 5, 0, 8, 40, 40, {m_top}, 1",
            f"Style: SceneTitle, {font_name}, {font_title}, &H00FFFFFF, &H000000FF, &H00000000, &HB0000000, 1, 0, 0, 0, 100, 100, 1, 0, 3, 6, 0, 8, 40, 40, {m_title}, 1",
            f"Style: VoiceCaption, {font_name}, {font_voice}, &H00FFFFFF, &H000000FF, &H00000000, &HB0000000, 1, 0, 0, 0, 100, 100, 0, 0, 3, 4, 0, 2, 40, 40, {m_voice}, 1",
            f"Style: BottomCTA, {font_name}, {font_cta}, {accent_ass}, &H000000FF, &H00000000, &HB0000000, 1, 0, 0, 0, 100, 100, 1, 0, 3, 6, 0, 2, 40, 40, {m_cta}, 1",
            "",
            "[Events]",
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        ]

        current_time = 0.0
        num_scenes = len(scenes)

        for i, scene in enumerate(scenes):
            duration = scene.get("duration_seconds", 4) if isinstance(scene, dict) else getattr(scene, "duration_seconds", 4)
            start_time = current_time
            end_time = current_time + duration

            start_str = self._format_ass_time(start_time)
            end_str = self._format_ass_time(end_time)

            if i == 0 and (hook_head or hook_text):
                badge_src = self._clean_text(hook_head or hook_text)[:34].upper()
                if badge_src:
                    ass_lines.append(f"Dialogue: 0,{start_str},{end_str},TopHook,,0,0,0,,{badge_src}")

            raw_title = scene.get("on_screen_text", "") if isinstance(scene, dict) else getattr(scene, "on_screen_text", "")
            if not raw_title:
                raw_title = scene.get("visual", "") if isinstance(scene, dict) else getattr(scene, "visual", "")
            if raw_title:
                wrapped_title = self._wrap_text(raw_title, max_chars=title_chars)
                ass_lines.append(f"Dialogue: 1,{start_str},{end_str},SceneTitle,,0,0,0,,{wrapped_title}")

            raw_voice = scene.get("voiceover", "") if isinstance(scene, dict) else getattr(scene, "voiceover", "")
            if raw_voice:
                wrapped_voice = self._wrap_text(raw_voice, max_chars=voice_chars)
                ass_lines.append(f"Dialogue: 2,{start_str},{end_str},VoiceCaption,,0,0,0,,{wrapped_voice}")

            if i == num_scenes - 1 and cta_text:
                cta_badge = self._clean_text(cta_text)[:38].upper()
                if cta_badge:
                    ass_lines.append(f"Dialogue: 3,{start_str},{end_str},BottomCTA,,0,0,0,,{cta_badge}")

            current_time += duration

        with open(output_path, "w", encoding="utf-8") as f:
            f.write("\n".join(ass_lines))

        return output_path

    async def _download_file(self, url: str, path: str) -> bool:
        try:
            async with httpx.AsyncClient(timeout=60.0) as client:
                res = await client.get(url, follow_redirects=True)
                if res.status_code == 200 and len(res.content) > 1000:
                    with open(path, "wb") as f:
                        f.write(res.content)
                    return True
                else:
                    logger.warning(f"Image download returned status {res.status_code} for {url}")
        except Exception as e:
            logger.warning(f"Failed to download image {url}: {e}")
        return False

    def _find_fallback_image(self, fallback_name: str = "general") -> str:
        from app.ai.image.generator import CURATED_CATEGORY_IMAGES, ImageGenerator
        cat = ImageGenerator()._detect_category(fallback_name)
        curated_list = CURATED_CATEGORY_IMAGES.get(cat, CURATED_CATEGORY_IMAGES["general"])
        local_target = os.path.join(self.temp_dir, f"curated_fb_{cat}.jpg")
        if os.path.exists(local_target) and os.path.getsize(local_target) > 5000:
            return local_target
        try:
            import urllib.request
            req = urllib.request.Request(curated_list[0], headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=12) as r:
                content = r.read()
                if len(content) > 5000:
                    with open(local_target, "wb") as f:
                        f.write(content)
                    return local_target
        except Exception as e:
            logger.warning(f"Could not download fallback image: {e}")
        return self._create_solid_backdrop(os.path.join(self.temp_dir, "fallback_backdrop.jpg"))

    def _create_solid_backdrop(self, target_path: str) -> str:
        """Creates a clean 9:16 dark gradient backdrop image when no visual asset is available."""
        if os.path.exists(target_path):
            return target_path
        os.makedirs(os.path.dirname(target_path), exist_ok=True)
        img = Image.new("RGB", (1080, 1920), (15, 12, 36))
        img.save(target_path, format="JPEG", quality=90)
        return target_path

    async def _resolve_image_path(
        self,
        image_url_or_path: str,
        temp_prefix: str,
        product_name: str = "general",
        allow_fallback: bool = True,
    ) -> Optional[str]:
        if not image_url_or_path:
            return self._find_fallback_image(product_name) if allow_fallback else None

        # Normalize localhost/127.0.0.1 URLs directly to relative disk paths first (prevents self-HTTP deadlocks)
        raw_val = image_url_or_path.strip()
        if raw_val.startswith(("http://localhost", "https://localhost", "http://127.0.0.1", "https://127.0.0.1")):
            raw_val = re.sub(r"^https?://(localhost|127\.0\.0\.1)(:\d+)?", "", raw_val)

        if "uploads/" in raw_val:
            from app.services.media_store import restore_media_from_db
            restored = await restore_media_from_db(raw_val)
            if restored and os.path.exists(restored):
                return restored

        clean_path = raw_val.lstrip("/\\")
        if os.path.exists(clean_path):
            return clean_path
        if os.path.exists(raw_val):
            return raw_val

        if raw_val.startswith("data:image/"):
            try:
                import base64 as _b64
                b64_part = raw_val.split(",", 1)[1]
                out_p = os.path.join(self.temp_dir, f"{temp_prefix}.png")
                with open(out_p, "wb") as _f:
                    _f.write(_b64.b64decode(b64_part))
                return out_p
            except Exception:
                pass

        if raw_val.startswith("http"):
            ext = ".mp4" if ".mp4" in raw_val.lower() else ".jpg"
            local_path = os.path.join(self.temp_dir, f"{temp_prefix}{ext}")
            ok = await self._download_file(raw_val, local_path)
            if ok and os.path.exists(local_path):
                return local_path
            return self._find_fallback_image(product_name) if allow_fallback else None

        base_name = os.path.basename(raw_val)
        for d in ["media/videos", "media", "uploads/logos", "uploads/brands", "uploads/reels", "uploads/enhanced", "uploads/products", "uploads"]:
            cand = os.path.join(d, base_name)
            if os.path.exists(cand):
                return cand

        return self._find_fallback_image(product_name) if allow_fallback else None

    def _build_brand_badge_overlay(
        self,
        *,
        job_id: str,
        logo_path: Optional[str],
        brand_name: Optional[str],
        brand_colors: Optional[Dict[str, str]],
        target_w: int,
    ) -> Optional[str]:
        """Builds a crisp semi-transparent top-corner PNG pill displaying Brand Logo + Brand Name."""
        clean_name = (brand_name or "").strip()
        if not logo_path and not clean_name:
            return None
        try:
            from PIL import ImageDraw, ImageFont

            scale = max(0.75, target_w / 1080.0)
            logo_sz = int(round(64 * scale)) if logo_path else 0
            pad_x = int(round(20 * scale))
            pad_y = int(round(14 * scale))
            gap = int(round(14 * scale)) if (logo_path and clean_name) else 0
            font_sz = int(round(28 * scale))

            font = None
            for f_cand in [
                "C:/Windows/Fonts/segoeui.ttf",
                "C:/Windows/Fonts/arialbd.ttf",
                "C:/Windows/Fonts/arial.ttf",
                "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            ]:
                if os.path.exists(f_cand):
                    try:
                        font = ImageFont.truetype(f_cand, font_sz)
                        break
                    except Exception:
                        pass
            if font is None:
                font = ImageFont.load_default()

            label = clean_name[:26]
            dummy = Image.new("RGBA", (10, 10), (0, 0, 0, 0))
            ddraw = ImageDraw.Draw(dummy)
            if label:
                tb = ddraw.textbbox((0, 0), label, font=font)
                text_w = max(0, tb[2] - tb[0])
                text_h = max(0, tb[3] - tb[1])
            else:
                text_w, text_h = 0, 0

            pill_w = max(80, pad_x * 2 + logo_sz + gap + text_w)
            pill_h = max(logo_sz + pad_y * 2, text_h + pad_y * 2 + 6)
            badge = Image.new("RGBA", (pill_w, pill_h), (0, 0, 0, 0))
            draw = ImageDraw.Draw(badge)

            primary_hex = (brand_colors or {}).get("primary") or "#7C3AED"
            h_col = primary_hex.lstrip("#")
            if len(h_col) == 6:
                accent_rgb = (int(h_col[0:2], 16), int(h_col[2:4], 16), int(h_col[4:6], 16), 210)
            else:
                accent_rgb = (124, 58, 237, 210)

            draw.rounded_rectangle(
                [0, 0, pill_w - 1, pill_h - 1],
                radius=pill_h // 2,
                fill=(12, 14, 28, 185),
                outline=accent_rgb,
                width=max(2, int(round(2 * scale))),
            )

            cursor_x = pad_x
            if logo_path and os.path.exists(logo_path):
                with Image.open(logo_path) as raw_logo:
                    lg = raw_logo.convert("RGBA")
                    lg.thumbnail((logo_sz, logo_sz), Image.Resampling.LANCZOS)
                    lw, lh = lg.size
                    corner_r = max(4, min(lw, lh) // 5)
                    mask = Image.new("L", (lw, lh), 0)
                    ImageDraw.Draw(mask).rounded_rectangle([0, 0, lw - 1, lh - 1], radius=corner_r, fill=255)
                    lg.putalpha(mask)
                    ly = (pill_h - lh) // 2
                    badge.paste(lg, (cursor_x, ly), lg)
                cursor_x += logo_sz + gap

            if label:
                ty = (pill_h - text_h) // 2 - 2
                draw.text((cursor_x, max(4, ty)), label, font=font, fill=(255, 255, 255, 245))

            out_badge = os.path.join(self.temp_dir, f"{job_id}_brand_badge.png")
            badge.save(out_badge, "PNG")
            return out_badge
        except Exception as err:
            logger.warning(f"Brand badge build skipped: {err}")
            return logo_path

    def _create_macro_detail_crop(self, src_img_path: str, target_path: str) -> str:
        """
        Extracts a high-resolution craftsmanship macro detail crop from the authentic product image.
        Focuses on the central material texture with enhanced micro-contrast.
        """
        try:
            with Image.open(src_img_path) as img:
                img = img.convert("RGB")
                w, h = img.size
                # Crop center 55%
                left = int(w * 0.22)
                top = int(h * 0.25)
                right = int(w * 0.78)
                bottom = int(h * 0.80)
                cropped = img.crop((left, top, right, bottom))
                
                # Enhance micro-contrast for authentic texture presentation
                enhancer = ImageEnhance.Contrast(cropped)
                enhanced = enhancer.enhance(1.15)
                enhancer_sharp = ImageEnhance.Sharpness(enhanced)
                macro_img = enhancer_sharp.enhance(1.25)
                
                macro_img.save(target_path, format="JPEG", quality=95)
                return target_path
        except Exception as e:
            logger.warning(f"Failed to create macro detail crop: {e}")
            return src_img_path

    def _get_bgm_for_style(self, style: Optional[str] = None) -> Optional[str]:
        if not style or style.lower() in ["none", "off", "false"]:
            return None
        st = style.lower().strip()
        candidates = [
            f"assets/music/{st}.mp3",
            f"assets/music/{st}.ogg",
            f"uploads/audio/bgm/{st}.mp3",
            "assets/music/cinematic.mp3",
            "assets/music/bgm.mp3",
            "assets/music/bgm.ogg"
        ]
        for c in candidates:
            if os.path.exists(c) and os.path.getsize(c) > 5000:
                logger.info(f"Resolved background music track for '{style}': {c}")
                return c
        return self.bgm_path

    def _get_camera_motion_filter(
        self,
        motion_type: str,
        frames: int,
        fps: int = 30,
        target_w: int = 720,
        target_h: int = 1280,
    ) -> str:
        """
        Generates genuine cinematic camera motions for the target video orientation:
        1. lateral_dolly_right: Smooth horizontal tracking pan right
        2. lateral_dolly_left: Smooth horizontal tracking pan left
        3. push_in: Controlled cinematic push towards hero focal center
        4. macro_scan: Diagonal craftsmanship glide across texture
        5. pedestal_tilt: Low-angle crane pedestal rising from base to top
        6. pull_out: Smooth pull-back reveal framing the Call to Action
        7. arc_glide: Curved orbital gimbal glide
        """
        m = (motion_type or "").lower().replace("-", "_").replace(" ", "_")
        size = f"{target_w}x{target_h}"

        if "push" in m or "dolly_in" in m or "zoom_in" in m:
            # Cinematic Push-In (Smooth sinusoidal deceleration towards product center)
            return f"zoompan=z='min(1.04+0.18*(sin(PI/2*on/{frames})),1.22)':x='(iw-iw/zoom)*0.50':y='(ih-ih/zoom)*0.42':d={frames}:s={size}:fps={fps}"

        elif "left" in m or "dolly_left" in m or "pan_left" in m:
            # Lateral Dolly Left
            return f"zoompan=z='1.14':x='(iw-iw/zoom)*(0.85-0.70*(sin(PI/2*on/{frames})))':y='(ih-ih/zoom)*0.45':d={frames}:s={size}:fps={fps}"

        elif "macro" in m or "detail" in m or "texture" in m:
            # Macro Craftsmanship Diagonal Drift
            return f"zoompan=z='1.28':x='(iw-iw/zoom)*(0.20+0.55*(on/{frames}))':y='(ih-ih/zoom)*(0.30+0.35*(on/{frames}))':d={frames}:s={size}:fps={fps}"

        elif "pedestal" in m or "tilt" in m or "crane" in m or "low_angle" in m or "upward" in m:
            # Low-angle Pedestal Crane Reveal (rising from bottom to top)
            return f"zoompan=z='1.12':x='(iw-iw/zoom)*0.50':y='(ih-ih/zoom)*(0.85-0.70*(sin(PI/2*on/{frames})))':d={frames}:s={size}:fps={fps}"

        elif "pull" in m or "pull_out" in m or "dolly_out" in m or "reveal" in m:
            # Smooth Pull-Out Reveal
            return f"zoompan=z='max(1.20-0.14*(sin(PI/2*on/{frames})),1.04)':x='(iw-iw/zoom)*0.50':y='(ih-ih/zoom)*0.40':d={frames}:s={size}:fps={fps}"

        elif "orbit" in m or "arc" in m or "gimbal" in m:
            # Orbital Gimbal Arc
            return f"zoompan=z='1.10+0.06*sin(PI*on/{frames})':x='(iw-iw/zoom)*(0.5+0.35*cos(PI*on/{frames}))':y='(ih-ih/zoom)*(0.45+0.25*sin(PI*on/{frames}))':d={frames}:s={size}:fps={fps}"

        else:
            # Default: Lateral Dolly Right (Smooth horizontal tracking glide)
            return f"zoompan=z='1.14':x='(iw-iw/zoom)*(0.15+0.70*(sin(PI/2*on/{frames})))':y='(ih-ih/zoom)*0.45':d={frames}:s={size}:fps={fps}"

    async def compose_reel(
        self,
        video_segments: List[str],
        audio_url: str = None,
        brand_colors: Dict[str, str] = None,
        captions: str = None,
        logo_url: str = None,
        script: Any = None,
        product_name: str = "product",
        music_style: str = "cinematic",
        captions_enabled: bool = False,
        voiceover_mode: str = "ai",
        font_family: str = None,
        aspect_ratio: str = "9:16",
        scene_audio_tracks: Optional[List[Dict[str, Any]]] = None,
        brand_name: Optional[str] = None,
        include_logo: bool = True,
        **kwargs
    ) -> str:
        if not HAS_FFMPEG:
            logger.error("imageio-ffmpeg is not installed.")
            raise Exception("FFmpeg not available for composition")

        if not video_segments or not video_segments[0]:
            raise Exception("No visual assets provided for composition")

        ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
        job_id = str(uuid.uuid4())
        fps = 30

        ratio_map = {
            "1:1": (1080, 1080),
            "4:5": (1080, 1350),
            "16:9": (1920, 1080),
            "9:16": (1080, 1920),
        }
        target_w, target_h = ratio_map.get((aspect_ratio or "9:16").strip(), (1080, 1920))
        buf_w = int(round(target_w * 1.28))
        buf_h = int(round(target_h * 1.28))
        buf_w -= buf_w % 2
        buf_h -= buf_h % 2

        scenes = []
        if script and hasattr(script, "scenes") and script.scenes:
            scenes = script.scenes
        elif script and isinstance(script, dict) and script.get("scenes"):
            scenes = script["scenes"]
        else:
            class DummyScene:
                def __init__(self, dur, movement):
                    self.duration_seconds = dur
                    self.on_screen_text = "Featured Collection"
                    self.voiceover = ""
                    self.visual = "Product Showcase"
                    self.camera_movement = movement
            total_dur = getattr(script, "duration_seconds", 15) if script else 15
            movements = ["lateral_dolly_right", "push_in", "macro_scan", "pull_out"]
            scenes = [DummyScene(max(3, total_dur // 4), movements[i % 4]) for i in range(4)]

        # Ordered sequence of cinematic camera motions across scenes
        default_motions = [
            "lateral_dolly_right",   # Scene 0: Wide Hero Establishing Track
            "push_in",               # Scene 1: 3/4 Perspective Controlled Push
            "macro_scan",            # Scene 2: Craftsmanship & Texture Macro Glide
            "pull_out",              # Scene 3: Hero Outro Pull-Back for CTA
            "pedestal_tilt",         # Scene 4+: Low-Angle Pedestal Crane
            "arc_glide"              # Scene 5+: Gimbal Orbit
        ]

        scene_video_files = []
        total_duration = 0.0
        video_cursors: dict[str, float] = {}

        scene_tasks = []
        render_sem = asyncio.Semaphore(3)
        unique_seg_count = len(set(video_segments))
        direct_video_scenes: List[Dict[str, Any]] = []
        all_direct_video = True

        for i, sc in enumerate(scenes):
            seg_img_raw = video_segments[i % len(video_segments)]
            local_img_path = await self._resolve_image_path(seg_img_raw, f"{job_id}_img_{i}", product_name=product_name)
            if not local_img_path or not os.path.exists(local_img_path):
                local_img_path = await self._resolve_image_path(video_segments[0], f"{job_id}_img_0", product_name=product_name)

            duration = sc.get("duration_seconds", 4) if isinstance(sc, dict) else getattr(sc, "duration_seconds", 4)
            total_duration += duration
            frames = int(duration * fps)

            # Determine motion & transition for this scene
            sc_motion = sc.get("camera_movement", None) if isinstance(sc, dict) else getattr(sc, "camera_movement", None)
            if not sc_motion or sc_motion.strip().lower() in ["none", "static"]:
                sc_motion = default_motions[i % len(default_motions)]
            sc_trans = (sc.get("transition", "fade") if isinstance(sc, dict) else getattr(sc, "transition", "fade")) or "fade"

            # If Scene 2 represents macro/detail and we only have 1 input image, synthesize macro detail crop
            if (
                local_img_path
                and not local_img_path.lower().endswith((".mp4", ".mov", ".webm", ".mkv"))
                and (i == 2 or "macro" in sc_motion or "texture" in sc_motion)
                and unique_seg_count <= 1
            ):
                macro_crop_path = os.path.join(self.temp_dir, f"{job_id}_macro_crop_{i}.jpg")
                local_img_path = self._create_macro_detail_crop(local_img_path, macro_crop_path)
                sc_motion = "macro_scan"

            camera_filter = self._get_camera_motion_filter(sc_motion, frames, fps, target_w, target_h)
            is_video = bool(local_img_path) and local_img_path.lower().endswith((".mp4", ".mov", ".webm", ".mkv"))
            fade_in_d = min(0.24, duration * 0.10)
            fade_out_d = min(0.28, duration * 0.12)
            fade_out_st = max(0.0, duration - fade_out_d)
            fade_color = ":c=white" if "flash" in sc_trans.lower() else ""
            # Only apply fade-in on very first scene and fade-out on final scene so interior cuts NEVER flash black!
            fade_parts = []
            if i == 0:
                fade_parts.append(f"fade=t=in:st=0:d={fade_in_d}{fade_color}")
            if i == len(scenes) - 1:
                fade_parts.append(f"fade=t=out:st={fade_out_st}:d={fade_out_d}")
            fade_filter = ("," + ",".join(fade_parts)) if fade_parts else ""

            if is_video:
                prev_cursor = video_cursors.get(local_img_path, 0.0)
                is_reused_clip = prev_cursor > 0.0
                seek_offset = min(prev_cursor, 3.0) if is_reused_clip else 0.0
                video_cursors[local_img_path] = prev_cursor + float(duration)
                crop_step = (
                    "crop=iw*0.86:ih*0.86:(iw-ow)/2:(ih-oh)/2,"
                    if is_reused_clip else ""
                )
                vf_body = (
                    f"{crop_step}scale={target_w}:{target_h}:force_original_aspect_ratio=increase:flags=lanczos,"
                    f"crop={target_w}:{target_h},setsar=1,"
                    "eq=contrast=1.03:brightness=0.01:saturation=1.04,unsharp=3:3:0.35:3:3:0.0"
                    f"{fade_filter}"
                )
                direct_video_scenes.append({
                    "path": local_img_path,
                    "seek": seek_offset,
                    "duration": float(duration),
                    "vf_body": vf_body,
                })
            else:
                all_direct_video = False
                scene_out_path = os.path.join(self.temp_dir, f"{job_id}_scene_{i}.mp4")
                scene_video_files.append(scene_out_path)
                vf = (
                    f"[0:v]scale={buf_w}:{buf_h}:force_original_aspect_ratio=increase,crop={buf_w}:{buf_h},setsar=1[buf];"
                    f"[buf]{camera_filter}[mot];"
                    "[mot]eq=contrast=1.05:brightness=0.01:saturation=1.06,unsharp=5:5:0.5:5:5:0.0,vignette=PI/4"
                    f"{fade_filter},setsar=1[v]"
                )
                cmd_scene = [
                    ffmpeg_exe, "-y",
                    "-loop", "1",
                    "-i", local_img_path,
                    "-filter_complex", vf,
                    "-map", "[v]",
                    "-t", str(duration),
                    "-r", str(fps),
                    "-c:v", "libx264",
                    "-preset", "ultrafast",
                    "-crf", "18",
                    "-threads", "0",
                    "-pix_fmt", "yuv420p",
                    scene_out_path
                ]

                async def _render_one(idx_s: int = i, cmd_s=cmd_scene):
                    async with render_sem:
                        proc = await asyncio.to_thread(lambda: subprocess.run(cmd_s, stdout=subprocess.PIPE, stderr=subprocess.PIPE))
                        if proc.returncode != 0:
                            logger.error(f"FFmpeg scene {idx_s} failed: {proc.stderr.decode('utf-8', errors='ignore')}")
                            raise Exception(f"Failed to compose reel scene {idx_s}")

                scene_tasks.append(_render_one())

        if all_direct_video and direct_video_scenes:
            pass  # Single-pass FFmpeg directly reads raw AI clips into final render below
        else:
            for d_i, d_sc in enumerate(direct_video_scenes):
                scene_out_path = os.path.join(self.temp_dir, f"{job_id}_scene_v_{d_i}.mp4")
                scene_video_files.append(scene_out_path)
                cmd_scene = [
                    ffmpeg_exe, "-y",
                    "-stream_loop", "-1",
                    "-ss", f"{d_sc['seek']:.2f}",
                    "-i", d_sc["path"],
                    "-filter_complex", f"[0:v]{d_sc['vf_body']}[v]",
                    "-map", "[v]",
                    "-t", str(d_sc["duration"]),
                    "-r", str(fps),
                    "-c:v", "libx264",
                    "-preset", "ultrafast",
                    "-crf", "18",
                    "-threads", "0",
                    "-pix_fmt", "yuv420p",
                    scene_out_path,
                ]

                async def _render_vid(idx_s: int = d_i, cmd_s=cmd_scene):
                    async with render_sem:
                        proc = await asyncio.to_thread(lambda: subprocess.run(cmd_s, stdout=subprocess.PIPE, stderr=subprocess.PIPE))
                        if proc.returncode != 0:
                            raise Exception(f"Failed to compose reel video scene {idx_s}")

                scene_tasks.append(_render_vid())

            if scene_tasks:
                await asyncio.gather(*scene_tasks)

        # Subtitles generation if captions are enabled
        ass_path = None
        if captions_enabled and script:
            ass_path = os.path.join(self.temp_dir, f"{job_id}.ass")
            self._generate_ass(script, ass_path, brand_colors, font_family, target_w=target_w, target_h=target_h)

        out_filename = f"{job_id}.mp4"
        output_path = os.path.join(self.output_dir, out_filename)

        inputs = []
        single_pass_video = all_direct_video and bool(direct_video_scenes)
        if single_pass_video:
            for d_sc in direct_video_scenes:
                inputs.extend(["-stream_loop", "-1", "-ss", f"{d_sc['seek']:.2f}", "-t", f"{d_sc['duration']:.2f}", "-i", d_sc["path"]])
            n_scenes = len(direct_video_scenes)
        else:
            for p in scene_video_files:
                inputs.extend(["-i", p])
            n_scenes = len(scene_video_files)

        # Multi-character / storyteller per-scene voice tracks (with single-track fallback)
        valid_scene_tracks: List[Dict[str, Any]] = []
        if voiceover_mode != "none" and scene_audio_tracks:
            for tr in scene_audio_tracks:
                raw_p = tr.get("audio_path")
                if not raw_p:
                    continue
                loc_p = str(raw_p).lstrip("/\\")
                if os.path.exists(loc_p) and os.path.getsize(loc_p) > 200:
                    valid_scene_tracks.append({**tr, "local_path": loc_p})

        voice_input_indices: List[int] = []
        local_audio = None
        if valid_scene_tracks:
            for tr in valid_scene_tracks:
                inputs.extend(["-i", tr["local_path"]])
                voice_input_indices.append(n_scenes + len(voice_input_indices))
            has_voice = True
            next_input_idx = n_scenes + len(voice_input_indices)
        else:
            if audio_url and voiceover_mode != "none":
                local_audio = audio_url.lstrip("/\\")
                if not os.path.exists(local_audio):
                    local_audio = None
            has_voice = local_audio is not None and os.path.exists(local_audio)
            if has_voice:
                inputs.extend(["-i", local_audio])
            else:
                inputs.extend(["-f", "lavfi", "-t", str(total_duration), "-i", "anullsrc=channel_layout=stereo:sample_rate=44100"])
            voice_input_idx = n_scenes
            next_input_idx = voice_input_idx + 1

        # Background music
        selected_bgm = self._get_bgm_for_style(music_style)
        has_bgm = selected_bgm is not None and os.path.exists(selected_bgm)
        if has_bgm:
            inputs.extend(["-stream_loop", "-1", "-i", selected_bgm])
            bgm_input_idx = next_input_idx
            next_input_idx += 1

        # Brand logo + brand name badge overlay (never fall back to a random stock image)
        local_logo = None
        if logo_url and include_logo:
            local_logo = await self._resolve_image_path(
                logo_url,
                f"{job_id}_logo",
                product_name="brand_logo",
                allow_fallback=False,
            )
            if not local_logo or not os.path.exists(local_logo):
                local_logo = None

        brand_overlay_path = self._build_brand_badge_overlay(
            job_id=job_id,
            logo_path=local_logo,
            brand_name=brand_name,
            brand_colors=brand_colors,
            target_w=target_w,
        )
        has_logo = brand_overlay_path is not None and os.path.exists(brand_overlay_path)
        if has_logo:
            inputs.extend(["-i", brand_overlay_path])
            logo_input_idx = next_input_idx

        # Video concatenation and audio mixing
        if single_pass_video:
            sar_normalizers = ";".join([f"[{j}:v]{d_sc['vf_body']},fps={fps}[v{j}]" for j, d_sc in enumerate(direct_video_scenes)])
        else:
            sar_normalizers = ";".join([f"[{j}:v]setsar=1[v{j}]" for j in range(n_scenes)])
        concat_inputs = "".join([f"[v{j}]" for j in range(n_scenes)])

        if has_logo:
            concat_v = (
                f"{sar_normalizers};{concat_inputs}concat=n={n_scenes}:v=1:a=0[concat_base];"
                f"[concat_base][{logo_input_idx}:v]overlay=main_w-overlay_w-32:36[raw_v]"
            )
        else:
            concat_v = f"{sar_normalizers};{concat_inputs}concat=n={n_scenes}:v=1:a=0[raw_v]"

        # Overlay subtitles if enabled
        if ass_path and os.path.exists(ass_path):
            escaped_ass = ass_path.replace("\\", "/").replace(":", "\\:")
            video_filter = f"{concat_v};[raw_v]subtitles='{escaped_ass}':charenc=UTF-8[v]"
        else:
            video_filter = f"{concat_v};[raw_v]copy[v]"

        # Dynamic Audio Ducking: synchronize per-character/storyteller tracks without amix volume drop
        if valid_scene_tracks:
            track_filters = []
            track_labels = []
            for k, (tr, inp_i) in enumerate(zip(valid_scene_tracks, voice_input_indices)):
                sc_dur = max(1.0, float(tr.get("scene_duration") or 4.0))
                act_dur = float(tr.get("actual_audio_duration") or 0.0)
                ls_offset = max(0.0, float(tr.get("lipsync_offset_sec") or 0.0))
                start_ms = max(0, int(round((float(tr.get("start_time") or 0.0) + ls_offset) * 1000)))
                eff_dur = max(1.0, sc_dur - ls_offset)
                fit_tempo = 1.0
                if act_dur > eff_dur and eff_dur > 1.2:
                    # Gentle natural speedup up to 1.22x so speech never cuts off mid-word
                    fit_tempo = min(1.22, max(1.0, act_dur / max(1.0, eff_dur - 0.08)))
                tempo_part = f",atempo={fit_tempo:.3f}" if fit_tempo > 1.02 else ""
                fade_end = max(0.0, eff_dur - 0.09)
                delay_part = f",adelay={start_ms}|{start_ms}" if start_ms > 0 else ""
                lbl = f"va{k}"
                track_filters.append(
                    f"[{inp_i}:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo"
                    f"{tempo_part},atrim=0:{eff_dur:.2f},afade=t=out:st={fade_end:.2f}:d=0.08,"
                    f"highpass=f=85,equalizer=f=3000:t=q:w=1.2:g=2.0,"
                    f"acompressor=threshold=-20dB:ratio=2.5:attack=10:release=120,volume=1.35"
                    f"{delay_part}[{lbl}]"
                )
                track_labels.append(f"[{lbl}]")

            n_tracks = len(track_labels)
            if n_tracks == 1:
                mix_expr = f"{track_labels[0]}apad=whole_dur={total_duration},atrim=0:{total_duration},asplit=2[v_audio][v_ctrl]"
            else:
                # FFmpeg 4.2.2 amix scales inputs by 1/N; restore exact full speech energy before ducking & mixing
                mix_expr = (
                    f"{''.join(track_labels)}amix=inputs={n_tracks}:duration=longest:dropout_transition=0,"
                    f"volume={float(n_tracks):.2f},"
                    f"apad=whole_dur={total_duration},atrim=0:{total_duration},asplit=2[v_audio][v_ctrl]"
                )
            voice_chain = ";".join(track_filters) + ";" + mix_expr
            if has_bgm:
                audio_filter = (
                    f"{voice_chain};"
                    f"[{bgm_input_idx}:a]volume=0.26[bgm_pre];"
                    f"[bgm_pre][v_ctrl]sidechaincompress=threshold=0.025:ratio=6:attack=15:release=320:makeup=1.0[bgm_ducked];"
                    f"[v_audio]volume=1.15[v_out];"
                    # Final amix=inputs=2 also halves amplitude in FFmpeg 4.2.2 -> restore 2.0x + safety limiter
                    f"[v_out][bgm_ducked]amix=inputs=2:duration=first:dropout_transition=2,volume=2.0,alimiter=limit=0.95,atrim=0:{total_duration}[a]"
                )
            else:
                audio_filter = f"{voice_chain};[v_audio]volume=1.25,alimiter=limit=0.95[a];[v_ctrl]anullsink"
        elif has_bgm and has_voice:
            audio_filter = (
                f"[{voice_input_idx}:a]apad=whole_dur={total_duration},atrim=0:{total_duration},asplit=2[v_audio][v_ctrl];"
                f"[{bgm_input_idx}:a]volume=0.35[bgm_pre];"
                f"[bgm_pre][v_ctrl]sidechaincompress=threshold=0.03:ratio=5:attack=25:release=400:makeup=1.0[bgm_ducked];"
                f"[v_audio]volume=1.8[v_out];"
                f"[v_out][bgm_ducked]amix=inputs=2:duration=first:dropout_transition=2,atrim=0:{total_duration}[a]"
            )
        elif has_bgm and not has_voice:
            audio_filter = (
                f"[{bgm_input_idx}:a]volume=0.88,"
                f"afade=t=in:ss=0:d=0.8,afade=t=out:st={max(0, total_duration - 1.2)}:d=1.2,alimiter=limit=0.95,atrim=0:{total_duration}[a]"
            )
        else:
            audio_filter = f"[{voice_input_idx}:a]apad=whole_dur={total_duration},atrim=0:{total_duration},volume=1.5,alimiter=limit=0.95[a]"

        filter_complex = f"{video_filter};{audio_filter}"

        cmd_final = [
            ffmpeg_exe, "-y",
            *inputs,
            "-filter_complex", filter_complex,
            "-map", "[v]",
            "-map", "[a]",
            "-t", str(total_duration),
            "-r", str(fps),
            "-c:v", "libx264",
            "-preset", "superfast",
            "-threads", "0",
            "-b:v", "3200k",
            "-maxrate", "4200k",
            "-bufsize", "6000k",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac",
            "-b:a", "192k",
            output_path
        ]

        def run_final_render():
            logger.info(f"Rendering final cinematic Reel: {' '.join(cmd_final)}")
            return subprocess.run(cmd_final, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

        final_proc = await asyncio.to_thread(run_final_render)
        if final_proc.returncode != 0:
            err = final_proc.stderr.decode("utf-8", errors="ignore")
            logger.error(f"FFmpeg final composition failed: {err}")
            # If subtitles filter failed (e.g. fontconfig issue on Windows), retry without subtitles filter
            if "subtitles" in filter_complex and ("font" in err.lower() or "subtitles" in err.lower()):
                logger.warning("Retrying final composition without burned subtitles filter...")
                fallback_filter = f"{concat_v};[raw_v]copy[v];{audio_filter}"
                cmd_fallback = [
                    ffmpeg_exe, "-y",
                    *inputs,
                    "-filter_complex", fallback_filter,
                    "-map", "[v]",
                    "-map", "[a]",
                    "-t", str(total_duration),
                    "-r", str(fps),
                    "-c:v", "libx264",
                    "-preset", "superfast",
                    "-threads", "0",
                    "-b:v", "3200k",
                    "-pix_fmt", "yuv420p",
                    "-c:a", "aac",
                    "-b:a", "192k",
                    output_path
                ]
                retry_proc = await asyncio.to_thread(lambda: subprocess.run(cmd_fallback, stdout=subprocess.PIPE, stderr=subprocess.PIPE))
                if retry_proc.returncode != 0:
                    raise Exception(f"Failed to compose final reel video: {retry_proc.stderr.decode('utf-8', errors='ignore')}")
            else:
                raise Exception("Failed to compose final reel video")

        # Clean up temporary scene mp4 files asynchronously
        for sc_file in scene_video_files:
            try:
                if os.path.exists(sc_file):
                    os.remove(sc_file)
            except Exception:
                pass

        for tmp_p in (local_logo, brand_overlay_path):
            if tmp_p and str(tmp_p).startswith(self.temp_dir) and os.path.exists(tmp_p):
                try:
                    os.remove(tmp_p)
                except Exception:
                    pass

        if ass_path and os.path.exists(ass_path):
            try:
                os.remove(ass_path)
            except Exception:
                pass

        logger.info(f"Cinematic Reel successfully created: /{self.output_dir}/{out_filename}")
        return f"/{self.output_dir}/{out_filename}"

    async def reframe_reel(
        self,
        video_url: str,
        target_aspect_ratio: str = "9:16",
    ) -> Dict[str, Any]:
        """
        Reframes an already-generated reel MP4 to 9:16, 1:1, 16:9, or 4:5 within ~3-10 seconds
        using FFmpeg without re-calling any AI video generator, preserving audio bit-for-bit.
        """
        if not HAS_FFMPEG:
            raise Exception("FFmpeg is not installed on the server.")

        ratio_dims = {
            "9:16": (1080, 1920),
            "1:1": (1080, 1080),
            "16:9": (1920, 1080),
            "4:5": (1080, 1350),
        }
        ar = (target_aspect_ratio or "9:16").strip()
        if ar not in ratio_dims:
            raise ValueError(f"Unsupported aspect ratio '{ar}'. Choose 9:16, 1:1, 16:9, or 4:5.")
        target_w, target_h = ratio_dims[ar]

        raw_src = (video_url or "").strip()
        if not raw_src:
            raise ValueError("video_url is required")

        temp_download: Optional[str] = None
        if raw_src.startswith(("http://", "https://")):
            temp_download = os.path.join(self.temp_dir, f"reframe_src_{uuid.uuid4().hex[:8]}.mp4")
            async with httpx.AsyncClient(timeout=45.0, follow_redirects=True) as client:
                resp = await client.get(raw_src)
                if resp.status_code != 200:
                    raise Exception(f"Failed to download source video ({resp.status_code})")
                with open(temp_download, "wb") as f:
                    f.write(resp.content)
            src_path = temp_download
        else:
            src_path = raw_src.lstrip("/\\")
            if not os.path.exists(src_path):
                raise FileNotFoundError(f"Source video not found: {raw_src}")

        ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
        # Probe source dimensions quickly to see if exact crop vs cinema bokeh backdrop fits best
        src_w, src_h = 0, 0
        try:
            probe = await asyncio.to_thread(
                lambda: subprocess.run([ffmpeg_exe, "-i", src_path], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
            )
            stderr_txt = probe.stderr.decode("utf-8", errors="ignore")
            m = re.search(r"Video:.*?\b(\d{3,4})x(\d{3,4})\b", stderr_txt)
            if m:
                src_w, src_h = int(m.group(1)), int(m.group(2))
        except Exception:
            pass

        in_ar = (src_w / src_h) if (src_w > 0 and src_h > 0) else 0.0
        out_ar = target_w / target_h
        close_aspect = bool(in_ar > 0 and abs(in_ar - out_ar) <= 0.18)

        safe_tag = ar.replace(":", "x")
        out_filename = f"reel_reframed_{safe_tag}_{uuid.uuid4().hex[:8]}.mp4"
        out_path = os.path.join(self.output_dir, out_filename)

        if close_aspect:
            vf = (
                f"[0:v]scale={target_w}:{target_h}:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop={target_w}:{target_h},setsar=1[v]"
            )
        else:
            # Downscale background 4x before gblur so software blur finishes ~16x faster (~3-6s total!)
            bw = max(64, (target_w // 4) & ~1)
            bh = max(64, (target_h // 4) & ~1)
            vf = (
                f"[0:v]split=2[fg_src][bg_src];"
                f"[bg_src]scale={bw}:{bh}:force_original_aspect_ratio=increase,"
                f"crop={bw}:{bh},gblur=sigma=8,eq=brightness=-0.10:saturation=0.92,"
                f"scale={target_w}:{target_h}:flags=bilinear,setsar=1[bg];"
                f"[fg_src]scale={target_w}:{target_h}:force_original_aspect_ratio=decrease:flags=lanczos,setsar=1[fg];"
                f"[bg][fg]overlay=(W-w)/2:(H-h)/2:shortest=1[v]"
            )

        cmd = [
            ffmpeg_exe, "-y",
            "-i", src_path,
            "-filter_complex", vf,
            "-map", "[v]",
            "-map", "0:a?",
            "-c:v", "libx264",
            "-preset", "ultrafast",
            "-crf", "22",
            "-threads", "0",
            "-pix_fmt", "yuv420p",
            "-c:a", "copy",
            "-movflags", "+faststart",
            out_path,
        ]
        proc = await asyncio.to_thread(lambda: subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE))
        if temp_download and os.path.exists(temp_download):
            try:
                os.remove(temp_download)
            except Exception:
                pass
        if proc.returncode != 0 or not os.path.exists(out_path):
            err = proc.stderr.decode("utf-8", errors="ignore")
            raise Exception(f"FFmpeg reel reframe failed: {err[:240]}")

        return {
            "video_url": f"/{self.output_dir}/{out_filename}",
            "media_url": f"/{self.output_dir}/{out_filename}",
            "aspect_ratio": ar,
            "width": target_w,
            "height": target_h,
        }