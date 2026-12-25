import io
import re
import base64
import json
import logging
from typing import Dict, Any, Optional, List, Union
from PIL import Image

from app.core.config import settings
from app.ai.base import AIProvider
from app.ai.openai_client import get_openai_client

logger = logging.getLogger(__name__)


def sanitize_secrets(msg: str) -> str:
    """Strips API keys, bearer tokens, or query secrets from error and log messages."""
    if not isinstance(msg, str):
        msg = str(msg)
    cleaned = re.sub(r'sk-[A-Za-z0-9_\-\.]{20,}', '[REDACTED_OPENAI_KEY]', msg)
    cleaned = re.sub(r'Bearer\s+[A-Za-z0-9_\-\.]+', 'Bearer [REDACTED]', cleaned)
    return cleaned


class OpenAIServiceError(Exception):
    """Base exception for OpenAI service operations."""
    def __init__(self, message: str, status_code: int = 500, error_code: str = "OPENAI_ERROR", details: Any = None):
        super().__init__(sanitize_secrets(message))
        self.message = sanitize_secrets(message)
        self.status_code = status_code
        self.error_code = error_code
        self.details = details


class OpenAIModelUnavailableError(OpenAIServiceError):
    """Raised when a requested OpenAI model is not accessible or deprecated."""
    def __init__(self, model: str, details: Any = None):
        msg = (
            f"OpenAI model '{model}' is unavailable or not accessible to this account (HTTP 404). "
            f"Details: {details}. Please configure a supported model in your environment settings."
        )
        super().__init__(msg, status_code=404, error_code="MODEL_UNAVAILABLE", details=details)


class OpenAIQuotaExceededError(OpenAIServiceError):
    """Raised when OpenAI rate limit or billing quota is exceeded."""
    def __init__(self, model: str, details: Any = None):
        msg = "AI credits or quota exhausted. Please recharge your OpenAI account credits to continue generating content and images."
        super().__init__(msg, status_code=429, error_code="QUOTA_EXCEEDED", details=details)


class OpenAIProvider(AIProvider):
    """
    Centralized OpenAI AI Provider implementing strict routing rules:
      - Text & Content Generation: gpt-4.1-mini
      - Image Generation & Editing: gpt-image-1-mini
    """

    def __init__(
        self,
        tier: str = "fast",
        model: Optional[str] = None,
        image_model: Optional[str] = None
    ):
        self.tier = tier
        self.text_model = model or getattr(settings, "OPENAI_TEXT_MODEL", "gpt-4.1-mini") or "gpt-4.1-mini"
        self.image_model = image_model or getattr(settings, "OPENAI_IMAGE_MODEL", "gpt-image-2") or "gpt-image-2"

    async def generate_text(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        images: Optional[List[Any]] = None,
        **kwargs
    ) -> Dict[str, Any]:
        """
        Executes text or multimodal vision generation using gpt-4.1-mini.
        Never uses image-generation models for text tasks.
        """
        client = get_openai_client()
        if not client:
            raise OpenAIServiceError("OPENAI_API_KEY is not configured.", status_code=500, error_code="CONFIG_MISSING")

        model_name = kwargs.get("model") or self.text_model
        temperature = kwargs.get("temperature", 0.7)
        max_tokens = kwargs.get("max_tokens", 4096)

        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})

        # Multimodal user content if images provided
        if images:
            content_list: List[Dict[str, Any]] = [{"type": "text", "text": prompt}]
            for img in images:
                if isinstance(img, str):
                    if img.startswith("data:image"):
                        content_list.append({"type": "image_url", "image_url": {"url": img}})
                    elif img.startswith("http://") or img.startswith("https://"):
                        content_list.append({"type": "image_url", "image_url": {"url": img}})
                    else:
                        # Assume base64 string
                        content_list.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{img}"}})
                elif isinstance(img, bytes):
                    b64 = base64.b64encode(img).decode("utf-8")
                    content_list.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}})
                elif isinstance(img, Image.Image):
                    buf = io.BytesIO()
                    img.convert("RGB").save(buf, format="JPEG", quality=90)
                    b64 = base64.b64encode(buf.getvalue()).decode("utf-8")
                    content_list.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}})
            messages.append({"role": "user", "content": content_list})
        else:
            messages.append({"role": "user", "content": prompt})

        call_kwargs: Dict[str, Any] = {
            "model": model_name,
            "messages": messages,
            "temperature": temperature,
        }
        if "response_format" in kwargs:
            call_kwargs["response_format"] = kwargs["response_format"]
        if max_tokens:
            call_kwargs["max_tokens"] = max_tokens

        try:
            response = await client.chat.completions.create(**call_kwargs)
            choice = response.choices[0]
            text = choice.message.content or ""
            usage_data = {}
            if hasattr(response, "usage") and response.usage:
                usage_data = {
                    "prompt_tokens": response.usage.prompt_tokens,
                    "completion_tokens": response.usage.completion_tokens,
                    "total_tokens": response.usage.total_tokens,
                }
            return {
                "text": text,
                "model": model_name,
                "provider": "openai",
                "usage": usage_data
            }
        except Exception as e:
            err_str = str(e)
            logger.error(f"OpenAI text generation error: {sanitize_secrets(err_str)}")
            if "404" in err_str or "model_not_found" in err_str:
                raise OpenAIModelUnavailableError(model_name, details=sanitize_secrets(err_str))
            if "429" in err_str or "insufficient_quota" in err_str or "rate_limit" in err_str:
                raise OpenAIQuotaExceededError(model_name, details=sanitize_secrets(err_str))
            raise OpenAIServiceError(sanitize_secrets(err_str), status_code=502)

    async def stream_text(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        **kwargs
    ):
        """Streams text chunks from OpenAI chat completions as they are generated."""
        client = get_openai_client()
        if not client:
            raise OpenAIServiceError("OPENAI_API_KEY is not configured.", status_code=500, error_code="CONFIG_MISSING")

        model_name = kwargs.get("model") or self.text_model
        temperature = kwargs.get("temperature", 0.7)
        max_tokens = kwargs.get("max_tokens", 350)
        image_url = kwargs.get("image_url")

        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        if image_url:
            messages.append({
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": image_url, "detail": "auto"}},
                ],
            })
        else:
            messages.append({"role": "user", "content": prompt})

        call_kwargs: Dict[str, Any] = {
            "model": model_name,
            "messages": messages,
            "temperature": temperature,
            "stream": True,
        }
        if max_tokens:
            call_kwargs["max_tokens"] = max_tokens

        try:
            stream = await client.chat.completions.create(**call_kwargs)
            async for chunk in stream:
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta.content
                if delta:
                    yield delta
        except Exception as e:
            err_str = str(e)
            logger.error(f"OpenAI streaming error: {sanitize_secrets(err_str)}")
            if "404" in err_str or "model_not_found" in err_str:
                raise OpenAIModelUnavailableError(model_name, details=sanitize_secrets(err_str))
            if "429" in err_str or "insufficient_quota" in err_str or "rate_limit" in err_str:
                raise OpenAIQuotaExceededError(model_name, details=sanitize_secrets(err_str))
            raise OpenAIServiceError(sanitize_secrets(err_str), status_code=502)

    async def generate_json(self, prompt: str, system_prompt: Optional[str] = None, **kwargs) -> Dict[str, Any]:
        """Generates structured JSON using gpt-4.1-mini with response_format json_object."""
        kwargs["response_format"] = {"type": "json_object"}
        res = await self.generate_text(prompt, system_prompt=system_prompt, **kwargs)
        raw_text = res.get("text", "").strip()

        # Clean markdown wrappers if any
        cleaned = re.sub(r"^```(?:json)?\s*", "", raw_text)
        cleaned = re.sub(r"\s*```$", "", cleaned)
        try:
            return json.loads(cleaned)
        except Exception:
            # Try to find outermost braces
            first_b = cleaned.find("{")
            last_b = cleaned.rfind("}")
            if first_b != -1 and last_b != -1 and last_b > first_b:
                try:
                    return json.loads(cleaned[first_b : last_b + 1])
                except Exception:
                    pass
            return {"error": "Failed to parse JSON response", "raw_text": raw_text}

    async def generate_image(
        self,
        prompt: str,
        size: str = "1024x1024",
        quality: Optional[str] = None,
        n: int = 1,
        **kwargs
    ) -> Dict[str, Any]:
        """
        Generates images using OpenAI image model (e.g. gpt-image-1-mini or dall-e-3).
        Never uses gpt-4.1-mini for image generation.
        """
        client = get_openai_client()
        if not client:
            raise OpenAIServiceError("OPENAI_API_KEY is not configured.", status_code=500, error_code="CONFIG_MISSING")

        model_name = kwargs.get("model") or self.image_model or "gpt-image-2"

        call_params = {
            "model": model_name,
            "prompt": prompt,
            "size": size,
            "n": n,
        }

        # Model-specific parameters
        if "gpt-image" in model_name.lower():
            # gpt-image-1-mini accepts quality: 'low', 'medium', 'high', 'auto'
            # and does NOT accept response_format parameter
            if quality and quality in ["low", "medium", "high", "auto"]:
                call_params["quality"] = quality
            else:
                call_params["quality"] = "auto"
        else:
            # DALL-E models
            if quality:
                call_params["quality"] = quality
            else:
                call_params["quality"] = "standard"
            if "response_format" in kwargs:
                call_params["response_format"] = kwargs["response_format"]

        try:
            resp = await client.images.generate(**call_params)
            image_data = []
            for item in resp.data:
                image_data.append({
                    "url": getattr(item, "url", None),
                    "b64_json": getattr(item, "b64_json", None),
                    "revised_prompt": getattr(item, "revised_prompt", None)
                })
            first_url = image_data[0].get("url") if image_data else None
            first_b64 = image_data[0].get("b64_json") if image_data else None

            return {
                "success": True,
                "model": model_name,
                "provider": "openai",
                "images": image_data,
                "url": first_url,
                "image_url": first_url,
                "b64_json": first_b64,
                "revised_prompt": image_data[0].get("revised_prompt") if image_data else prompt
            }
        except Exception as e:
            err_str = str(e)
            logger.error(f"OpenAI image generation error: {sanitize_secrets(err_str)}")
            if "404" in err_str or "model_not_found" in err_str:
                raise OpenAIModelUnavailableError(model_name, details=sanitize_secrets(err_str))
            if "429" in err_str or "insufficient_quota" in err_str:
                raise OpenAIQuotaExceededError(model_name, details=sanitize_secrets(err_str))
            raise OpenAIServiceError(sanitize_secrets(err_str), status_code=502)

    async def edit_image(
        self,
        image: Union[bytes, io.BufferedReader, Any],
        prompt: str,
        mask: Optional[Union[bytes, io.BufferedReader, Any]] = None,
        size: str = "1024x1024",
        **kwargs
    ) -> Dict[str, Any]:
        """
        Edits images using gpt-image-1-mini.
        """
        client = get_openai_client()
        if not client:
            raise OpenAIServiceError("OPENAI_API_KEY is not configured.", status_code=500, error_code="CONFIG_MISSING")

        model_name = kwargs.get("model") or self.image_model

        try:
            # Ensure image is properly formatted with filename & mimetype for OpenAI multipart upload
            formatted_image = image
            if isinstance(image, list):
                formatted_list = []
                for idx, item in enumerate(image):
                    if isinstance(item, bytes):
                        formatted_list.append((f"ref_{idx}.png", item, "image/png"))
                    elif isinstance(item, io.BytesIO):
                        formatted_list.append((f"ref_{idx}.png", item.getvalue(), "image/png"))
                    else:
                        formatted_list.append(item)
                formatted_image = formatted_list[0] if len(formatted_list) == 1 else formatted_list
            elif isinstance(image, bytes):
                formatted_image = ("product.png", image, "image/png")
            elif isinstance(image, io.BytesIO):
                formatted_image = ("product.png", image.getvalue(), "image/png")
            elif hasattr(image, "read") and not hasattr(image, "name"):
                data = image.read()
                formatted_image = ("product.png", data, "image/png")

            call_kwargs = {
                "model": model_name,
                "image": formatted_image,
                "prompt": prompt,
                "size": size,
            }
            if mask:
                formatted_mask = mask
                if isinstance(mask, bytes):
                    formatted_mask = ("mask.png", mask, "image/png")
                elif isinstance(mask, io.BytesIO):
                    formatted_mask = ("mask.png", mask.getvalue(), "image/png")
                call_kwargs["mask"] = formatted_mask
            if "quality" in kwargs and kwargs["quality"] in ("low", "medium", "high", "auto"):
                call_kwargs["quality"] = kwargs["quality"]
            if "input_fidelity" in kwargs:
                call_kwargs["input_fidelity"] = kwargs["input_fidelity"]
            elif "gpt-image-1" in str(model_name):
                call_kwargs["input_fidelity"] = "high"
            if "response_format" in kwargs:
                call_kwargs["response_format"] = kwargs["response_format"]

            try:
                resp = await client.images.edit(**call_kwargs)
            except Exception as param_err:
                if "quality" in call_kwargs or "input_fidelity" in call_kwargs:
                    call_kwargs.pop("quality", None)
                    call_kwargs.pop("input_fidelity", None)
                    resp = await client.images.edit(**call_kwargs)
                else:
                    raise param_err
            image_data = []
            for item in resp.data:
                image_data.append({
                    "url": getattr(item, "url", None),
                    "b64_json": getattr(item, "b64_json", None)
                })
            b64_top = image_data[0]["b64_json"] if (image_data and image_data[0].get("b64_json")) else None
            return {
                "success": True,
                "model": model_name,
                "provider": "openai",
                "images": image_data,
                "image_url": image_data[0]["url"] if image_data else None,
                "b64_json": b64_top,
            }
        except Exception as e:
            err_str = str(e)
            logger.error(f"OpenAI image edit error: {sanitize_secrets(err_str)}")
            if "404" in err_str or "model_not_found" in err_str:
                raise OpenAIModelUnavailableError(model_name, details=sanitize_secrets(err_str))
            if "429" in err_str or "insufficient_quota" in err_str:
                raise OpenAIQuotaExceededError(model_name, details=sanitize_secrets(err_str))
            raise OpenAIServiceError(sanitize_secrets(err_str), status_code=502)
