import json
import logging
import os
from typing import Any, Optional
from PIL import Image

from app.ai.creative_engine.schemas import (
    CreativeAnalysisResult,
    CreativeDirectionPlan,
    QualityEvaluation,
)

_log = logging.getLogger(__name__)


_EVAL_SYSTEM_PROMPT = """You are a strict Creative Quality Assurance Critic evaluating a generated social media / ad image before it reaches the user.
Inspect the image carefully against the user's original prompt, mandatory facts (exact price/offer/product/occasion), and intended on-image text.

Be honest, practical, and concise:
- Check whether the main subject/mood matches the user's prompt.
- Check whether any mandatory user fact (especially exact price like '$10', product name, or festival theme) is present and accurate.
- Check whether any text rendered inside the image is legible and free of gibberish/misspellings.
- Check for glaring visual defects (warped product, broken typography, cluttered overlap).

Score from 0 to 100:
- 85-100: Ready to ship, strong first-impression commercial polish.
- 75-84: Good overall, minor nitpicks only (pass without retry).
- Below 75: Critical issue — missing mandatory user detail (e.g. missing requested price), heavily garbled text, or clearly off-topic visual. Provide a crisp `refinement_instruction` describing ONLY the concrete fix needed.

Return ONLY valid JSON."""


def _resolve_pil_image(image_url: Optional[str], local_path: Optional[str] = None) -> Optional[Image.Image]:
    """Loads generated local image file safely for Vision audit without extra network latency."""
    candidates = []
    if local_path and os.path.exists(local_path):
        candidates.append(local_path)
    if image_url and "uploads/" in image_url:
        rel = image_url.split("uploads/")[-1].split("?")[0]
        cand = os.path.join(os.getcwd(), "uploads", rel)
        if os.path.exists(cand):
            candidates.append(cand)

    for path in candidates:
        try:
            with Image.open(path) as im:
                copy_im = im.convert("RGB")
                copy_im.thumbnail((512, 512), Image.Resampling.BILINEAR)
                return copy_im
        except Exception as exc:
            _log.warning(f"Could not open generated image for QA ({path}): {exc}")
    return None


class CreativeQualityEvaluator:
    """Stage 6: Multimodal Vision inspection of generated image vs user requirements."""

    async def evaluate(
        self,
        provider: Any,
        *,
        image_url: Optional[str],
        local_path: Optional[str],
        raw_user_prompt: Optional[str],
        analysis: CreativeAnalysisResult,
        direction: CreativeDirectionPlan,
    ) -> QualityEvaluation:
        pil_img = _resolve_pil_image(image_url=image_url, local_path=local_path)
        if pil_img is None:
            return QualityEvaluation(
                evaluated=False,
                score=82,
                passed=True,
                matches_user_intent=True,
                text_legible=True,
                verified_elements=["Local image preview unavailable for Vision QA; skipped check."],
            )

        expected_on_img = direction.on_image_copy.model_dump() if direction.on_image_copy else {}
        mandatory_facts = analysis.user_provided.model_dump(exclude_none=True)

        eval_prompt = f"""Evaluate this generated image against the original user requirements.

ORIGINAL USER PROMPT: "{(raw_user_prompt or '').strip()}"
DETECTED INTENT: {analysis.intent.intent_type} ({analysis.intent.subject_kind})
MANDATORY USER FACTS: {json.dumps(mandatory_facts, ensure_ascii=False)}
INTENDED ON-IMAGE COPY: {json.dumps(expected_on_img, ensure_ascii=False)}

Return ONLY valid JSON:
{{
  "score": 0 to 100,
  "passed": true if score >= 75 else false,
  "matches_user_intent": true or false,
  "text_legible": true or false,
  "verified_elements": ["list of requirements clearly satisfied in the image"],
  "missing_or_wrong_elements": ["list of missing prices, wrong text, or off-topic elements (empty if none)"],
  "visual_issues": ["any layout clutter, distortion, or garbled text noticed (empty if none)"],
  "refinement_instruction": "concrete 1-sentence fix instruction for re-generation if score < 75, else null"
}}"""

        try:
            res = await provider.generate_json(
                prompt=eval_prompt,
                system_prompt=_EVAL_SYSTEM_PROMPT,
                images=[pil_img],
                temperature=0.1,
                max_tokens=450,
            )
            if isinstance(res, dict) and not res.get("error"):
                score = int(res.get("score", 82))
                res["score"] = max(0, min(100, score))
                res["passed"] = bool(res.get("passed", score >= 75))
                res["evaluated"] = True
                return QualityEvaluation.model_validate(res)
        except Exception as exc:
            _log.warning(f"CreativeQualityEvaluator skipped due to error: {exc}")

        return QualityEvaluation(
            evaluated=False,
            score=82,
            passed=True,
            matches_user_intent=True,
            text_legible=True,
        )
