import os
import uuid
import logging
import asyncio
from abc import ABC, abstractmethod
from typing import Dict, Optional, Tuple
from app.core.config import settings

logger = logging.getLogger(__name__)


# Distinct Neural Voice Pools (Native Microsoft Edge Neural voice actors at natural pitch)
_CHARACTER_FEMALE_VOICES = [
    ("hi-IN-SwaraNeural", "+2%", "+0Hz"),
    ("en-IN-NeerjaNeural", "+2%", "+0Hz"),
    ("en-US-JennyNeural", "+1%", "+0Hz"),
    ("en-US-AriaNeural", "+1%", "+0Hz"),
]

_CHARACTER_MALE_VOICES = [
    ("hi-IN-MadhurNeural", "+2%", "+0Hz"),
    ("en-IN-PrabhatNeural", "+2%", "+0Hz"),
    ("en-US-GuyNeural", "+1%", "+0Hz"),
    ("en-US-AndrewNeural", "+1%", "+0Hz"),
]

_ENGLISH_FEMALE_VOICES = [
    ("en-US-AriaNeural", "+1%", "+0Hz"),
    ("en-IN-NeerjaNeural", "+2%", "+0Hz"),
    ("en-US-JennyNeural", "+1%", "+0Hz"),
]

_ENGLISH_MALE_VOICES = [
    ("en-US-AndrewNeural", "+1%", "+0Hz"),
    ("en-IN-PrabhatNeural", "+2%", "+0Hz"),
    ("en-US-GuyNeural", "+1%", "+0Hz"),
]

# OpenAI gpt-4o-mini-tts / tts-1 distinct voice mappings
_OPENAI_FEMALE_VOICES = ["coral", "nova", "shimmer", "sage"]
_OPENAI_MALE_VOICES = ["onyx", "echo", "ash", "fable"]


def resolve_speaker_voice_profile(
    *,
    language: str,
    speaker_id: str = "narrator",
    speaker_role: str = "narrator",
    speaker_gender: str = "female",
    voice_style: str = "warm_storyteller",
    speaker_index: int = 0,
    explicit_voice: Optional[str] = None,
) -> Dict[str, str]:
    """
    Assigns a consistent, distinct Neural TTS voice + pitch/rate tuning per speaker_id.
    Ensures:
    - Multiple characters get genuinely different voices (alternating male/female/timbre).
    - Storyteller reels (no character) get a rich, warm cinematic narrator voice.
    """
    lang_low = (language or "Hinglish").lower()
    is_hindi_or_hinglish = ("hinglish" in lang_low) or ("hindi" in lang_low)
    gender = (speaker_gender or "female").lower()
    role = (speaker_role or "narrator").lower()
    style = (voice_style or "").lower()

    if explicit_voice and ("Neural" in explicit_voice or "en-" in explicit_voice or "hi-" in explicit_voice):
        return {
            "edge_voice": explicit_voice,
            "rate": "+2%",
            "pitch": "+0Hz",
            "openai_voice": "onyx" if gender == "male" else "coral",
            "instruction": f"Speak naturally in {language} in an expressive {voice_style} tone.",
        }

    # Professional Female Narrator default when NO human character speaks (NO_HUMAN_NARRATION)
    if role == "narrator" or "storyteller" in (speaker_id or "").lower():
        if is_hindi_or_hinglish:
            if gender == "male" and "character" in role:
                edge_v, rate, pitch = "hi-IN-MadhurNeural", "-1%", "+0Hz"
                oa_v = "onyx"
            else:
                edge_v, rate, pitch = "hi-IN-SwaraNeural", "-1%", "+0Hz"
                oa_v = "nova"
        else:
            if gender == "male" and "character" in role:
                edge_v, rate, pitch = "en-US-AndrewNeural", "-1%", "+0Hz"
                oa_v = "onyx"
            else:
                edge_v, rate, pitch = "en-US-AriaNeural", "-1%", "+0Hz"
                oa_v = "sage"
        return {
            "edge_voice": edge_v,
            "rate": rate,
            "pitch": pitch,
            "openai_voice": oa_v,
            "instruction": (
                f"Speak as a warm, cinematic, engaging brand storyteller in {language}. "
                "Rich clarity, natural pauses, never robotic."
            ),
        }

    # Multi-character expressive voices
    if is_hindi_or_hinglish:
        pool = _CHARACTER_MALE_VOICES if gender == "male" else _CHARACTER_FEMALE_VOICES
    else:
        pool = _ENGLISH_MALE_VOICES if gender == "male" else _ENGLISH_FEMALE_VOICES

    edge_v, rate, pitch = pool[speaker_index % len(pool)]
    oa_pool = _OPENAI_MALE_VOICES if gender == "male" else _OPENAI_FEMALE_VOICES
    oa_v = oa_pool[speaker_index % len(oa_pool)]
    return {
        "edge_voice": edge_v,
        "rate": rate,
        "pitch": pitch,
        "openai_voice": oa_v,
        "instruction": (
            f"Speak in a natural, lively, conversational Indian {language} social creator voice "
            f"matching style '{voice_style or 'excited_creator'}'. Sound like a real person talking on camera."
        ),
    }


class VoiceProvider(ABC):
    @abstractmethod
    async def generate_audio(
        self,
        text: str,
        language: str = "Hinglish",
        voice: Optional[str] = None,
        speed: float = 1.0,
        rate_override: Optional[str] = None,
        pitch_override: Optional[str] = None,
        style_instruction: Optional[str] = None,
    ) -> str:
        pass


class MockVoiceProvider(VoiceProvider):
    """Simulates TTS generation without external API calls."""

    async def generate_audio(
        self,
        text: str,
        language: str = "Hinglish",
        voice: Optional[str] = None,
        speed: float = 1.0,
        rate_override: Optional[str] = None,
        pitch_override: Optional[str] = None,
        style_instruction: Optional[str] = None,
    ) -> str:
        logger.info(f"MockVoiceProvider: Simulating TTS for language={language}, voice={voice}")
        await asyncio.sleep(0.2)
        output_dir = "uploads/audio"
        os.makedirs(output_dir, exist_ok=True)
        fake_filename = f"{uuid.uuid4()}.mp3"
        return f"/uploads/audio/{fake_filename}"


class OpenAITTSVoiceProvider(VoiceProvider):
    """
    Studio-quality OpenAI TTS (gpt-4o-mini-tts / tts-1 fallback) supporting
    distinct character voices and expressive storytelling instructions.
    """

    def __init__(self):
        self.output_dir = "uploads/audio"
        os.makedirs(self.output_dir, exist_ok=True)
        self.api_key = getattr(settings, "OPENAI_API_KEY", None) or os.getenv("OPENAI_API_KEY", "")

    async def generate_audio(
        self,
        text: str,
        language: str = "Hinglish",
        voice: Optional[str] = None,
        speed: float = 1.0,
        rate_override: Optional[str] = None,
        pitch_override: Optional[str] = None,
        style_instruction: Optional[str] = None,
    ) -> str:
        if not self.api_key:
            raise RuntimeError("OPENAI_API_KEY missing for OpenAITTSVoiceProvider")

        from openai import AsyncOpenAI
        client = AsyncOpenAI(api_key=self.api_key)
        allowed = {"alloy", "ash", "ballad", "coral", "echo", "fable", "onyx", "nova", "sage", "shimmer"}
        chosen_voice = voice if (voice in allowed) else "coral"
        filename = f"{uuid.uuid4()}.mp3"
        output_path = os.path.join(self.output_dir, filename)
        clamped_speed = min(max(float(speed or 1.0), 0.75), 1.35)

        try:
            kwargs = {
                "model": "gpt-4o-mini-tts",
                "voice": chosen_voice,
                "input": text,
                "speed": clamped_speed,
            }
            if style_instruction:
                kwargs["instructions"] = style_instruction
            async with client.audio.speech.with_streaming_response.create(**kwargs) as response:
                with open(output_path, "wb") as f:
                    async for chunk in response.iter_bytes():
                        f.write(chunk)
        except Exception:
            async with client.audio.speech.with_streaming_response.create(
                model="tts-1",
                voice=chosen_voice if chosen_voice in {"alloy", "echo", "fable", "onyx", "nova", "shimmer"} else "nova",
                input=text,
                speed=clamped_speed,
            ) as response:
                with open(output_path, "wb") as f:
                    async for chunk in response.iter_bytes():
                        f.write(chunk)

        if os.path.exists(output_path) and os.path.getsize(output_path) > 500:
            logger.info(f"OpenAITTS generated audio: {output_path} (voice={chosen_voice})")
            return f"/uploads/audio/{filename}"
        raise RuntimeError("OpenAITTS produced an empty file")


class PiperVoiceProvider(VoiceProvider):
    """Piper TTS provider (falls back to GTTS/Mock on Windows)."""

    def __init__(self):
        self.piper_path = getattr(settings, "PIPER_PATH", "piper")
        self.voices_dir = getattr(settings, "PIPER_VOICES_DIR", "./piper_voices")
        self.output_dir = "uploads/audio"
        os.makedirs(self.output_dir, exist_ok=True)

    async def generate_audio(
        self,
        text: str,
        language: str = "Hinglish",
        voice: Optional[str] = None,
        speed: float = 1.0,
        rate_override: Optional[str] = None,
        pitch_override: Optional[str] = None,
        style_instruction: Optional[str] = None,
    ) -> str:
        gtts = GTTSVoiceProvider()
        return await gtts.generate_audio(text=text, language=language, voice=voice, speed=speed)


class GTTSVoiceProvider(VoiceProvider):
    """gTTS fallback provider."""

    def __init__(self):
        self.output_dir = "uploads/audio"
        os.makedirs(self.output_dir, exist_ok=True)

    async def generate_audio(
        self,
        text: str,
        language: str = "Hinglish",
        voice: Optional[str] = None,
        speed: float = 1.0,
        rate_override: Optional[str] = None,
        pitch_override: Optional[str] = None,
        style_instruction: Optional[str] = None,
    ) -> str:
        logger.info(f"GTTSVoiceProvider: Generating fallback audio for language={language}")
        lang_code = "en"
        tld = "co.in"
        if language and language.lower() == "hindi":
            lang_code = "hi"
            tld = "com"

        filename = f"{uuid.uuid4()}.mp3"
        output_path = os.path.join(self.output_dir, filename)

        def _generate():
            from gtts import gTTS
            tts = gTTS(text=text, lang=lang_code, tld=tld, slow=(speed < 1.0))
            tts.save(output_path)

        try:
            await asyncio.to_thread(_generate)
            return f"/uploads/audio/{filename}"
        except Exception as e:
            logger.warning(f"GTTS generation failed: {e}. Falling back to mock voice.")
            return await MockVoiceProvider().generate_audio(text=text, language=language, voice=voice, speed=speed)


class EdgeTTSVoiceProvider(VoiceProvider):
    """
    Microsoft Edge Neural TTS Provider with distinct Indian multi-character voices,
    storyteller voice tuning, and automatic OpenAI Neural TTS / gTTS fallback.
    """

    def __init__(self):
        self.output_dir = "uploads/audio"
        os.makedirs(self.output_dir, exist_ok=True)

    async def generate_audio(
        self,
        text: str,
        language: str = "Hinglish",
        voice: Optional[str] = None,
        speed: float = 1.0,
        rate_override: Optional[str] = None,
        pitch_override: Optional[str] = None,
        style_instruction: Optional[str] = None,
    ) -> str:
        lang_str = (language or "").lower()
        if "hinglish" in lang_str or "hindi" in lang_str:
            selected_voice = "hi-IN-SwaraNeural"
        else:
            selected_voice = "en-IN-NeerjaNeural"

        if voice and ("Neural" in voice or "en-" in voice or "hi-" in voice):
            selected_voice = voice

        rate_str = rate_override or "+0%"
        if not rate_override:
            if speed > 1.0:
                rate_str = f"+{int((speed - 1.0) * 100)}%"
            elif speed < 1.0:
                rate_str = f"-{int((1.0 - speed) * 100)}%"
        pitch_str = pitch_override or "+0Hz"

        filename = f"{uuid.uuid4()}.mp3"
        output_path = os.path.join(self.output_dir, filename)

        try:
            import edge_tts
            communicate = edge_tts.Communicate(
                text=text,
                voice=selected_voice,
                rate=rate_str,
                pitch=pitch_str,
            )
            await communicate.save(output_path)

            if os.path.exists(output_path) and os.path.getsize(output_path) > 800:
                logger.info(
                    f"EdgeTTS generated audio: {output_path} "
                    f"(voice={selected_voice}, rate={rate_str}, pitch={pitch_str})"
                )
                return f"/uploads/audio/{filename}"
        except Exception as e:
            logger.warning(f"EdgeTTS generation failed ({selected_voice}): {e}. Trying OpenAI TTS fallback...")

        # Fallback 1: Expressive OpenAI Neural TTS
        if getattr(settings, "OPENAI_API_KEY", None):
            try:
                oa_voice = "onyx" if ("Madhur" in selected_voice or "Prabhat" in selected_voice or "Guy" in selected_voice) else "coral"
                return await OpenAITTSVoiceProvider().generate_audio(
                    text=text,
                    language=language,
                    voice=oa_voice,
                    speed=speed,
                    style_instruction=style_instruction,
                )
            except Exception as oa_err:
                logger.warning(f"OpenAI TTS fallback failed: {oa_err}. Falling back to gTTS.")

        # Fallback 2: gTTS
        try:
            return await GTTSVoiceProvider().generate_audio(text=text, language=language, voice=voice, speed=speed)
        except Exception:
            return await MockVoiceProvider().generate_audio(text=text, language=language, voice=voice, speed=speed)


def get_voice_provider() -> VoiceProvider:
    provider_name = (getattr(settings, "VOICE_PROVIDER", "edge-tts") or "edge-tts").lower().strip()
    prefer_neural = bool(getattr(settings, "REEL_USE_NEURAL_VOICE", True))

    if provider_name == "mock":
        return MockVoiceProvider()
    if provider_name == "piper":
        return PiperVoiceProvider()
    if provider_name == "openai":
        return OpenAITTSVoiceProvider()

    # Automatically upgrade legacy VOICE_PROVIDER=gtts setups to Neural Multi-Character TTS when available
    if provider_name in ("edge-tts", "auto") or prefer_neural:
        try:
            import edge_tts  # noqa: F401
            return EdgeTTSVoiceProvider()
        except ImportError:
            if getattr(settings, "OPENAI_API_KEY", None):
                return OpenAITTSVoiceProvider()
            return GTTSVoiceProvider()

    return GTTSVoiceProvider()
