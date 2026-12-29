import json
import logging
from datetime import date, datetime, timedelta, timezone
from typing import List, Optional
from bson import ObjectId

logger = logging.getLogger(__name__)

# --- Static Indian Festival Calendar ---
# Dates that follow the Gregorian calendar are hardcoded per year.
# Lunar-based festivals (Diwali, Holi, Eid, etc.) are listed for 2025-2027.
INDIAN_FESTIVALS = [
    # 2025
    {"name": "Makar Sankranti",   "date": "2025-01-14", "emoji": "🪁"},
    {"name": "Republic Day",       "date": "2025-01-26", "emoji": "🇮🇳"},
    {"name": "Holi",               "date": "2025-03-14", "emoji": "🎨"},
    {"name": "Ram Navami",         "date": "2025-04-06", "emoji": "🪷"},
    {"name": "Akshaya Tritiya",    "date": "2025-04-30", "emoji": "✨"},
    {"name": "Eid ul-Fitr",        "date": "2025-03-30", "emoji": "🌙"},
    {"name": "Independence Day",   "date": "2025-08-15", "emoji": "🇮🇳"},
    {"name": "Raksha Bandhan",     "date": "2025-08-09", "emoji": "🎁"},
    {"name": "Janmashtami",        "date": "2025-08-16", "emoji": "🪭"},
    {"name": "Onam",               "date": "2025-09-05", "emoji": "🌸"},
    {"name": "Gandhi Jayanti",     "date": "2025-10-02", "emoji": "🕊️"},
    {"name": "Navratri",           "date": "2025-10-02", "emoji": "🎉"},
    {"name": "Dussehra",           "date": "2025-10-12", "emoji": "🪷"},
    {"name": "Dhanteras",          "date": "2025-10-20", "emoji": "💰"},
    {"name": "Diwali",             "date": "2025-10-20", "emoji": "🪔"},
    {"name": "Bhai Dooj",          "date": "2025-10-23", "emoji": "🎊"},
    {"name": "Christmas",          "date": "2025-12-25", "emoji": "🎄"},
    {"name": "New Year",           "date": "2025-12-31", "emoji": "🎊"},
    # 2026
    {"name": "Makar Sankranti",   "date": "2026-01-14", "emoji": "🪁"},
    {"name": "Republic Day",       "date": "2026-01-26", "emoji": "🇮🇳"},
    {"name": "Holi",               "date": "2026-03-03", "emoji": "🎨"},
    {"name": "Eid ul-Fitr",        "date": "2026-03-20", "emoji": "🌙"},
    {"name": "Ram Navami",         "date": "2026-03-26", "emoji": "🪷"},
    {"name": "Akshaya Tritiya",    "date": "2026-04-19", "emoji": "✨"},
    {"name": "Independence Day",   "date": "2026-08-15", "emoji": "🇮🇳"},
    {"name": "Raksha Bandhan",     "date": "2026-08-28", "emoji": "🎁"},
    {"name": "Janmashtami",        "date": "2026-09-05", "emoji": "🪭"},
    {"name": "Gandhi Jayanti",     "date": "2026-10-02", "emoji": "🕊️"},
    {"name": "Navratri",           "date": "2026-09-21", "emoji": "🎉"},
    {"name": "Dussehra",           "date": "2026-10-01", "emoji": "🪷"},
    {"name": "Dhanteras",          "date": "2026-10-08", "emoji": "💰"},
    {"name": "Diwali",             "date": "2026-10-09", "emoji": "🪔"},
    {"name": "Christmas",          "date": "2026-12-25", "emoji": "🎄"},
    {"name": "New Year",           "date": "2026-12-31", "emoji": "🎊"},
    # 2027
    {"name": "Makar Sankranti",   "date": "2027-01-14", "emoji": "🪁"},
    {"name": "Republic Day",       "date": "2027-01-26", "emoji": "🇮🇳"},
    {"name": "Holi",               "date": "2027-03-22", "emoji": "🎨"},
    {"name": "Eid ul-Fitr",        "date": "2027-03-09", "emoji": "🌙"},
    {"name": "Independence Day",   "date": "2027-08-15", "emoji": "🇮🇳"},
    {"name": "Raksha Bandhan",     "date": "2027-08-17", "emoji": "🎁"},
    {"name": "Diwali",             "date": "2027-10-29", "emoji": "🪔"},
    {"name": "Christmas",          "date": "2027-12-25", "emoji": "🎄"},
    {"name": "New Year",           "date": "2027-12-31", "emoji": "🎊"},
]


FESTIVAL_REALISTIC_IMAGES = {
    "makar sankranti": "/images/festivals/makar_sankranti.png",
    "republic day": "/images/festivals/republic_day.png",
    "holi": "/images/festivals/holi.png",
    "eid ul-fitr": "/images/festivals/eid.png",
    "eid": "/images/festivals/eid.png",
    "ram navami": "/images/festivals/navratri.png",
    "akshaya tritiya": "/images/festivals/dhanteras.png",
    "independence day": "/images/festivals/republic_day.png",
    "raksha bandhan": "/images/festivals/rakhi.png",
    "janmashtami": "/images/festivals/navratri.png",
    "onam": "/images/festivals/onam.png",
    "gandhi jayanti": "/images/festivals/gandhi_ji.png",
    "navratri": "/images/festivals/navratri.png",
    "dussehra": "/images/festivals/navratri.png",
    "dhanteras": "/images/festivals/dhanteras.png",
    "diwali": "/images/festivals/diwali.png",
    "bhai dooj": "/images/festivals/rakhi.png",
    "christmas": "/images/festivals/christmas.png",
    "new year": "/images/festivals/new_year.png",
}


def get_festival_image_url(fest_name: str) -> str:
    name_lower = (fest_name or "").lower().strip()
    for k, v in FESTIVAL_REALISTIC_IMAGES.items():
        if k in name_lower:
            return v
    return "/images/festivals/diwali.png"


def get_upcoming_festivals(days_ahead: int = 30) -> List[dict]:
    """Returns festivals coming up within `days_ahead` days from today."""
    today = date.today()
    future = today + timedelta(days=days_ahead)
    upcoming = []
    for f in INDIAN_FESTIVALS:
        fest_date = date.fromisoformat(f["date"])
        if today <= fest_date <= future:
            days_left = (fest_date - today).days
            upcoming.append({**f, "days_left": days_left})
    return sorted(upcoming, key=lambda x: x["days_left"])


async def generate_festival_campaign(db, business_id: str, festival: dict, include_media: bool = True) -> Optional[dict]:
    """
    Fetches business context and prompts the AI to generate a full
    festival marketing campaign (5 Posts + 3 Reels + 2 Ads + Stories + Offer).
    Returns the campaign dict ready to be saved in MongoDB.
    """
    from app.ai.factory import AIProviderFactory

    # 1. Fetch business context
    business = await db["businesses"].find_one({"_id": ObjectId(business_id)})
    if not business:
        return None

    business_name = business.get("name", "Our Business")
    category = business.get("category", "General")
    target_audience = business.get("target_audience", "All customers")
    tone = business.get("brand_tone", "Friendly and professional")
    language = business.get("language", "Hinglish")

    # Fetch top products
    biz_query = {"$in": [business_id, ObjectId(business_id)]} if ObjectId.is_valid(business_id) else business_id
    products_cursor = db["products"].find({"business_id": biz_query}).limit(5)
    products = await products_cursor.to_list(length=5)
    product_names = [p.get("name", "") for p in products]
    products_str = ", ".join(product_names) if product_names else "general products"

    fest_name = festival["name"]
    fest_emoji = festival.get("emoji", "🎉")
    fest_date = festival["date"]

    prompt = f"""You are a top Indian marketing expert creating a {fest_name} campaign for a business.

Business Details:
- Name: {business_name}
- Category: {category}
- Target Audience: {target_audience}
- Tone: {tone}
- Language: {language}
- Top Products: {products_str}
- Festival: {fest_name} {fest_emoji} on {fest_date}

Generate exactly ONE Instagram Reel and ONE Instagram Post specifically for {fest_name}.

Output ONLY valid JSON, no markdown.

{{
  "assets": [
    {{
      "id": "reel_1",
      "type": "reel",
      "platform": "instagram",
      "content": {{
        "concept": "Reel concept",
        "title": "Reel title",
        "script": "Short video script",
        "scenes": ["Scene 1 description", "Scene 2 description", "Scene 3 description"],
        "visual_suggestions": "Visual suggestions",
        "image_prompt": "A highly detailed, photorealistic image prompt describing the cover image for this reel, visually stunning, festival theme",
        "on_screen_text": "On-screen text",
        "voiceover": "Voiceover/dialogue if required",
        "caption": "Instagram Caption",
        "description": "Description",
        "hashtags": "#Hashtag1 #Hashtag2",
        "cta": "Call-to-action (CTA)"
      }}
    }},
    {{
      "id": "post_1",
      "type": "post",
      "platform": "instagram",
      "content": {{
        "concept": "Post concept",
        "title": "Post title",
        "post_copy": "Post copy",
        "visual_suggestion": "Visual/design suggestion",
        "image_prompt": "A highly detailed, photorealistic image prompt describing the final image for this post, no text in image, beautiful lighting, festival theme",
        "caption": "Instagram Caption",
        "description": "Description",
        "hashtags": "#Hashtag1 #Hashtag2",
        "cta": "Call-to-action (CTA)"
      }}
    }}
  ]
}}"""

    ai_provider = AIProviderFactory.get_provider("openai")
    try:
        res = await ai_provider.generate_text(
            prompt=prompt,
            system_prompt="You are an elite Indian creative marketing director. Output only raw JSON with no markdown. Do not include any thinking or explanation. Ensure 100% culturally authentic Indian celebrations.",
            max_tokens=4096
        )
        raw = res.get("text", "{}").strip()
        
        # Strip <think>...</think> tags (Qwen3 models)
        import re
        raw = re.sub(r'<think>.*?</think>', '', raw, flags=re.DOTALL).strip()
        
        # Strip markdown code fences
        if "```" in raw:
            parts = raw.split("```")
            for part in parts:
                cleaned = part.strip()
                if cleaned.startswith("json"):
                    cleaned = cleaned[4:].strip()
                if cleaned.startswith("{"):
                    raw = cleaned
                    break
        
        # Find the JSON object in the text
        first_brace = raw.find("{")
        last_brace = raw.rfind("}")
        if first_brace != -1 and last_brace != -1:
            raw = raw[first_brace:last_brace + 1]
        
        logger.info(f"Festival AI raw response length: {len(raw)} chars")
        data = json.loads(raw)

        # Compute actual scheduled dates from days_left
        fest_date_obj = date.fromisoformat(festival["date"])
        campaign_start = fest_date_obj - timedelta(days=10)
        fest_img_url = get_festival_image_url(fest_name)

        for asset in data.get("assets", []):
            sched = campaign_start + timedelta(days=asset.get("day", 1) - 1)
            asset["scheduled_date"] = sched.isoformat()
            if "content" in asset and isinstance(asset["content"], dict):
                asset["content"]["image_url"] = fest_img_url

        if include_media:
            await _attach_runway_media(
                data.get("assets", []),
                fest_name=fest_name,
                business_name=business_name,
                business_category=category,
            )

        campaign_doc = {
            "business_id": business_id,
            "festival_name": fest_name,
            "festival_emoji": fest_emoji,
            "festival_date": festival["date"],
            "days_left": festival["days_left"],
            "status": "draft",
            "media_status": "completed" if (include_media or not _runway_enabled()) else "generating",
            "offer_strategy": data.get("offer_strategy", f"Special {fest_name} offer!"),
            "assets": data.get("assets", []),
            "created_at": datetime.now(timezone.utc),
        }
        return campaign_doc

    except Exception as e:
        logger.error(f"Failed to generate festival campaign for {fest_name}: {e}")
        return None


async def generate_all_upcoming_campaigns(db) -> int:
    """
    Weekly background job: For all businesses, check upcoming festivals
    and generate draft campaigns if they don't already exist.
    Returns the number of campaigns created.
    """
    count = 0
    upcoming = get_upcoming_festivals(days_ahead=21)
    if not upcoming:
        return 0

    businesses_cursor = db["businesses"].find({})
    businesses = await businesses_cursor.to_list(length=None)

    for business in businesses:
        business_id = str(business["_id"])
        for festival in upcoming:
            # Check if campaign already exists for this festival + business
            existing = await db["festival_campaigns"].find_one({
                "business_id": business_id,
                "festival_name": festival["name"],
                "festival_date": festival["date"],
            })
            if existing:
                continue

            campaign = await generate_festival_campaign(db, business_id, festival)
            if campaign:
                await db["festival_campaigns"].insert_one(campaign)
                count += 1
                logger.info(f"Generated {festival['name']} campaign for business {business_id}")

    return count

async def generate_festival_content(db, business_id: str, festival: dict, content_type: str, include_media: bool = True) -> dict:
    from app.ai.factory import AIProviderFactory
    import json
    import re
    from bson import ObjectId

    business = await db["businesses"].find_one({"_id": ObjectId(business_id)})
    if not business:
        return None

    business_name = business.get("name", "Our Business")
    category = business.get("category", "General")
    target_audience = business.get("target_audience", "All customers")
    tone = business.get("brand_tone", "Friendly, culturally authentic, celebratory, and professional")

    fest_name = festival["name"]
    fest_date = festival["date"]
    fest_emoji = festival.get("emoji", "🎉")

    if content_type == "reel":
        prompt = f"""You are an elite Indian creative marketing director and social media expert.
Generate an authentic, highly engaging, and realistic Instagram Reel concept for the festival "{fest_name}" {fest_emoji}.
Business Name: {business_name} ({category})
Brand Tone: {tone}
Target Audience: {target_audience}

Guidelines:
- Cultural Authenticity: Capture real Indian festival traditions, family warmth, authentic emotions, and festive joy for {fest_name}.
- Realistic & Relatable: Use natural Indian Hinglish or engaging Indian English. Avoid generic robotic cliches.
- Practical Storyboard: Include realistic camera movements, warm lighting, real Indian wardrobe (traditional wear, kurta, saree, festive colors), and relatable Indian setting.
- Visual Description: Detailed realistic scene breakdown.

Output ONLY valid JSON matching this schema exactly (no markdown code fences, no extra text):
{{
  "reel": {{
    "title": "Festive Reel Title",
    "concept": "Creative concept connecting {fest_name} with {business_name}",
    "hook": "First 3-second visual and audio hook that stops scrolling",
    "duration": "30 seconds",
    "music": "Recommended trending Indian festive track or traditional festive fusion",
    "caption": "Full Instagram caption with natural Indian festive enthusiasm and emojis",
    "hashtags": ["#{fest_name.replace(' ', '')}", "#IndianFestivals", "#TrendingReels"],
    "cta": "Clear call to action for the business",
    "thumbnail_text": "Bold text for the reel cover",
    "scenes": [
      {{
        "scene_number": 1,
        "duration": "0-5 sec",
        "visual": "Cinematic shot of real Indian festive morning preparation, warm ambient golden lighting",
        "on_screen_text": "Engaging hook text",
        "voiceover": "Natural friendly voiceover in Hinglish",
        "image_prompt": "Cinematic 8k realistic photo of Indian family celebrating {fest_name}, authentic Indian attire, warm festival lighting, photorealistic"
      }},
      {{
        "scene_number": 2,
        "duration": "5-15 sec",
        "visual": "Dynamic shot showcasing the festival celebration and brand connection",
        "on_screen_text": "Key festive message",
        "voiceover": "Storytelling narrative",
        "image_prompt": "Realistic Indian festive scene for {fest_name}, vibrant traditional decorations, authentic emotions"
      }},
      {{
        "scene_number": 3,
        "duration": "15-25 sec",
        "visual": "Customer joy and festive product/service experience",
        "on_screen_text": "Special {fest_name} offer",
        "voiceover": "Exclusive festival offer details",
        "image_prompt": "High end Indian lifestyle photography celebrating {fest_name}, realistic warm tones"
      }},
      {{
        "scene_number": 4,
        "duration": "25-30 sec",
        "visual": "Heartwarming festive greeting and celebratory finale",
        "on_screen_text": "Brand wishes and CTA",
        "voiceover": "Warm festive greeting and call to action",
        "image_prompt": "Heartwarming realistic Indian festive portrait with {fest_name} celebration, golden hour lighting"
      }}
    ]
  }}
}}"""
    elif content_type == "post":
        prompt = f"""You are an elite Indian creative marketing director and social media copywriter.
Generate an authentic, highly engaging, and realistic Social Media Post for the festival "{fest_name}" {fest_emoji}.
Business Name: {business_name} ({category})
Brand Tone: {tone}
Target Audience: {target_audience}

Guidelines:
- Cultural Depth: Truly reflect how Indians celebrate {fest_name} with reverence, joy, togetherness, and authentic rituals.
- Compelling Copy: Write a heartwarming yet high-converting caption in modern Indian style (friendly Hinglish / warm English).
- Visual Aesthetics: Describe a realistic photo shoot (no cartoons, no anime, genuine Indian models, authentic ethnic attire, festive ambience like diyas, rangoli, kites, or flowers depending on the festival).

Output ONLY valid JSON matching this schema exactly (no markdown code fences, no extra text):
{{
  "post": {{
    "title": "Festive Post Title",
    "headline": "Catchy headline for the post",
    "caption": "Full Instagram & Facebook caption with greetings, story, business festive offer, and emojis",
    "body": "Post main body copy highlighting the festival spirit and brand message",
    "cta": "Direct call to action (e.g., Visit store, Order online, DM us)",
    "hashtags": ["#{fest_name.replace(' ', '')}", "#IndianFestivals", "#{business_name.replace(' ', '')}"],
    "visual_concept": "Detailed creative direction for the graphic or photo",
    "image_prompt": "A photorealistic, 8k award-winning commercial photo of an Indian setting celebrating {fest_name}. Genuine Indian faces, traditional festive garments, natural joyful expressions, warm ambient lighting, beautiful authentic decorations, highly detailed, realistic texture, no cartoon, no anime, no AI distortion"
  }}
}}"""
    else:
        prompt = f"""You are an elite Indian creative marketing director and brand strategist.
Create a complete, realistic, and culturally rich 360-degree marketing campaign for "{fest_name}" {fest_emoji}.
Business Name: {business_name} ({category})
Brand Tone: {tone}
Target Audience: {target_audience}

Output ONLY valid JSON matching this schema exactly (no markdown code fences, no extra text):
{{
  "campaign": {{
    "name": "{fest_name} Celebration Campaign",
    "objective": "Brand awareness and festive sales growth",
    "target_audience": "{target_audience}",
    "offer": "Special {fest_name} festive discount or exclusive bundle",
    "duration": "10-day festive countdown"
  }},
  "reel": {{
    "title": "Festive Reel Title",
    "concept": "Creative Instagram reel concept celebrating {fest_name}",
    "hook": "Strong 3-second hook",
    "duration": "30 seconds",
    "music": "Trending Indian festive track or festive fusion",
    "caption": "Complete engaging reel caption with emojis",
    "hashtags": ["#{fest_name.replace(' ', '')}", "#FestiveVibes"],
    "cta": "Call to action",
    "thumbnail_text": "Cover text",
    "scenes": [
      {{"scene_number": 1, "duration": "0-7 sec", "visual": "Authentic Indian festive morning preparation", "on_screen_text": "Festive greeting hook", "voiceover": "Warm welcoming voiceover"}},
      {{"scene_number": 2, "duration": "7-18 sec", "visual": "Family and friends celebrating {fest_name} together", "on_screen_text": "Story moment", "voiceover": "Connecting emotion with brand"}},
      {{"scene_number": 3, "duration": "18-30 sec", "visual": "Celebratory conclusion and brand festive greeting", "on_screen_text": "Special Offer & CTA", "voiceover": "Festive wishes and CTA"}}
    ]
  }},
  "post": {{
    "title": "Festive Post Title",
    "headline": "Eye-catching Festive Headline",
    "caption": "Complete heartwarming social media caption for {fest_name}",
    "body": "Inspiring brand message connecting with customer festive sentiments",
    "cta": "Festive Offer CTA",
    "hashtags": ["#{fest_name.replace(' ', '')}", "#IndianTraditions"],
    "visual_concept": "Editorial quality Indian festive photo direction",
    "image_prompt": "Photorealistic 8k editorial photo celebrating {fest_name}, beautiful authentic Indian atmosphere, festive attire, warm cinematic lighting"
  }}
}}"""

    ai_provider = AIProviderFactory.get_provider("openai")
    try:
        res = await ai_provider.generate_text(
            prompt=prompt,
            system_prompt="You are an elite Indian creative marketing director and social media expert. Output only raw JSON with no markdown fences, no thinking, no explanation. Ensure 100% culturally authentic, realistic Indian celebrations.",
            max_tokens=4096
        )
        raw = res.get("text", "{}").strip()
        raw = re.sub(r'<think>.*?</think>', '', raw, flags=re.DOTALL).strip()
        
        if "`" in raw:
            parts = raw.split("`")
            for part in parts:
                cleaned = part.strip()
                if cleaned.startswith("json"):
                    cleaned = cleaned[4:].strip()
                if cleaned.startswith("{"):
                    raw = cleaned
                    break
                    
        first_brace = raw.find("{")
        last_brace = raw.rfind("}")
        if first_brace != -1 and last_brace != -1:
            raw = raw[first_brace:last_brace + 1]
            
        data = json.loads(raw)

        fest_img_url = get_festival_image_url(fest_name)
        assets = []
        if "reel" in data and isinstance(data["reel"], dict):
            data["reel"]["image_url"] = fest_img_url
            assets.append({
                "id": "reel_1",
                "type": "reel",
                "platform": "instagram",
                "scheduled_date": fest_date,
                "content": data["reel"]
            })
        if "post" in data and isinstance(data["post"], dict):
            data["post"]["image_url"] = fest_img_url
            assets.append({
                "id": "post_1",
                "type": "post",
                "platform": "instagram",
                "scheduled_date": fest_date,
                "content": data["post"]
            })

        if include_media:
            await _attach_runway_media(
                assets,
                fest_name=fest_name,
                business_name=business_name,
                business_category=category,
            )

        # Prepare document
        campaign_doc = {
            "business_id": business_id,
            "festival_name": fest_name,
            "festival_emoji": fest_emoji,
            "festival_date": fest_date,
            "content_type": content_type,
            "generated_content": data,
            "assets": assets,
            "media_status": "completed" if (include_media or not _runway_enabled()) else "generating",
            "offer_strategy": data.get("campaign", {}).get("offer") or f"Special {fest_name} Celebration Offer",
            "status": "generated"
        }
        return campaign_doc
    except Exception as e:
        logger.error(f"Error generating festival content for {fest_name}: {e}")
        return None


def _runway_enabled() -> bool:
    from app.core.config import settings
    import os
    provider = (getattr(settings, "VIDEO_PROVIDER", "") or "").lower().strip()
    has_key = bool(getattr(settings, "RUNWAYML_API_SECRET", None) or os.getenv("RUNWAYML_API_SECRET"))
    return provider == "runway" and has_key


async def generate_festival_asset_image(
    fest_name: str,
    image_prompt: Optional[str] = None,
    business_name: str = "Our Business",
    business_category: str = "Retail",
) -> str:
    """Generates a real AI image for a festival post using Runway, falling back to curated local festival art."""
    fallback = get_festival_image_url(fest_name)
    if not _runway_enabled():
        return fallback
    try:
        from app.ai.providers.runway_provider import RunwayVideoProvider
        runway = RunwayVideoProvider()
        prompt = (
            image_prompt
            or f"Photorealistic commercial festive celebration photo for Indian festival {fest_name} for {business_name} ({business_category}), warm lighting, authentic traditional Indian atmosphere, no text"
        )
        res = await runway.generate_image(prompt=prompt, aspect_ratio="1:1", quality="medium")
        return res.get("image_url") or fallback
    except Exception as err:
        logger.warning(f"Runway festival image generation fallback for {fest_name}: {err}")
        return fallback


async def generate_festival_asset_video(
    fest_name: str,
    reel_content: dict,
    business_name: str = "Our Business",
    business_category: str = "Retail",
) -> dict:
    """
    Generates a real 9:16 AI video for a festival reel using Runway Dev API when enabled,
    and falls back to VideoComposer (FFmpeg + voiceover + festive music + captions) using
    the festival visual asset so a real MP4 is always produced.
    """
    import os
    import subprocess
    import asyncio
    from app.services.facebook_service import _resolve_local_upload_path

    scenes_raw = reel_content.get("scenes") or []
    first_visual = ""
    if isinstance(scenes_raw, list) and scenes_raw:
        s0 = scenes_raw[0]
        first_visual = s0.get("visual", "") if isinstance(s0, dict) else str(s0)

    visual_prompt = (
        f"Cinematic vertical 9:16 commercial reel celebrating Indian festival {fest_name} for {business_name} ({business_category}). "
        f"{reel_content.get('concept') or ''} {first_visual} "
        f"Warm authentic festive Indian lighting, vibrant celebration, photorealistic 8k camera movement."
    ).strip()

    raw_video_url = None
    vid_res: dict = {}
    if _runway_enabled():
        try:
            from app.ai.providers.runway_provider import RunwayVideoProvider
            runway = RunwayVideoProvider()
            vid_res = await runway.generate_video(prompt=visual_prompt, duration=5, aspect_ratio="9:16")
            raw_video_url = vid_res.get("video_url")
        except Exception as rw_err:
            logger.warning(f"Runway festival video generation failed, falling back to VideoComposer: {rw_err}")

    fallback_img = reel_content.get("image_url") or get_festival_image_url(fest_name)
    local_img_path = _resolve_local_upload_path(fallback_img)
    resolved_local_str = str(local_img_path) if local_img_path else None
    if local_img_path and not raw_video_url:
        try:
            from PIL import Image
            with Image.open(local_img_path) as im:
                if (im.format or "").upper() not in ("JPEG", "PNG"):
                    os.makedirs("uploads/temp", exist_ok=True)
                    jpg_path = os.path.join("uploads", "temp", f"fest_{local_img_path.stem}.jpg")
                    im.convert("RGB").save(jpg_path, format="JPEG", quality=92)
                    resolved_local_str = jpg_path
        except Exception as img_conv_err:
            logger.warning(f"Festival image conversion notice: {img_conv_err}")
    visual_input = raw_video_url or resolved_local_str or fallback_img

    final_video_url = raw_video_url
    try:
        from app.ai.providers.voice_provider import get_voice_provider
        from app.ai.video.composer import VideoComposer

        norm_scenes = []
        for idx, sc in enumerate(scenes_raw[:4] if isinstance(scenes_raw, list) else []):
            if isinstance(sc, dict):
                norm_scenes.append({
                    "duration_seconds": 3,
                    "on_screen_text": sc.get("on_screen_text") or sc.get("visual") or f"Happy {fest_name}",
                    "voiceover": sc.get("voiceover") or "",
                    "visual": sc.get("visual") or visual_prompt,
                    "camera_movement": "push_in",
                })
            else:
                norm_scenes.append({
                    "duration_seconds": 3,
                    "on_screen_text": str(sc)[:60],
                    "voiceover": str(sc),
                    "visual": str(sc),
                    "camera_movement": "push_in",
                })

        if not norm_scenes:
            norm_scenes = [
                {
                    "duration_seconds": 4,
                    "on_screen_text": reel_content.get("hook") or f"Celebrate {fest_name}!",
                    "voiceover": reel_content.get("hook") or f"Happy {fest_name} from {business_name}!",
                    "visual": visual_prompt,
                    "camera_movement": "push_in",
                },
                {
                    "duration_seconds": 4,
                    "on_screen_text": reel_content.get("cta") or "Explore Our Festive Offers!",
                    "voiceover": reel_content.get("cta") or f"Celebrate {fest_name} with {business_name}!",
                    "visual": visual_prompt,
                    "camera_movement": "pull_out",
                },
            ]

        vo_text = " ".join(s["voiceover"] for s in norm_scenes if s.get("voiceover")).strip()
        audio_url = None
        if vo_text:
            try:
                audio_url = await get_voice_provider().generate_audio(text=vo_text, language="Hinglish", speed=1.05)
            except Exception as vo_err:
                logger.warning(f"Festival voiceover skipped: {vo_err}")

        script_payload = {
            "scenes": norm_scenes,
            "duration_seconds": sum(s["duration_seconds"] for s in norm_scenes),
            "hook": reel_content.get("hook") or f"Happy {fest_name}!",
            "cta": reel_content.get("cta") or f"Shop {business_name}",
        }
        composed_url = await VideoComposer().compose_reel(
            video_segments=[visual_input],
            audio_url=audio_url,
            script=script_payload,
            product_name=business_name,
            music_style="festive",
            captions_enabled=False,
            voiceover_mode="ai" if audio_url else "none",
        )
        if composed_url:
            final_video_url = composed_url
            if raw_video_url:
                raw_disk = raw_video_url.lstrip("/\\")
                if raw_video_url != composed_url and os.path.exists(raw_disk):
                    try:
                        os.remove(raw_disk)
                    except Exception:
                        pass
    except Exception as comp_err:
        logger.warning(f"Festival reel composition fallback failed: {comp_err}")

    if not final_video_url:
        return {"video_url": None, "image_url": fallback_img}

    # Extract cover frame thumbnail if available
    thumb_url = fallback_img
    try:
        import imageio_ffmpeg
        vid_disk = final_video_url.lstrip("/\\")
        if os.path.exists(vid_disk):
            os.makedirs("uploads/festivals", exist_ok=True)
            thumb_rel = f"/uploads/festivals/{os.path.splitext(os.path.basename(vid_disk))[0]}_thumb.jpg"
            thumb_disk = thumb_rel.lstrip("/")
            proc = await asyncio.to_thread(
                lambda: subprocess.run(
                    [imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-ss", "0.5", "-i", vid_disk, "-frames:v", "1", "-q:v", "3", thumb_disk],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
            )
            if proc.returncode == 0 and os.path.exists(thumb_disk):
                thumb_url = thumb_rel
    except Exception:
        pass

    return {
        "video_url": final_video_url,
        "image_url": thumb_url,
        "video_provider": "runway" if raw_video_url else "composer",
        "model": vid_res.get("model") if raw_video_url else "ffmpeg-composer",
    }


async def _attach_runway_media(
    assets: list,
    fest_name: str,
    business_name: str,
    business_category: str,
) -> None:
    """Sequentially enriches festival campaign assets with real Runway image/video URLs."""
    if not assets or not _runway_enabled():
        return

    for asset in assets:
        content = asset.get("content")
        if not isinstance(content, dict):
            continue
        atype = (asset.get("type") or "").lower()
        if atype == "post":
            img_url = await generate_festival_asset_image(
                fest_name=fest_name,
                image_prompt=content.get("image_prompt"),
                business_name=business_name,
                business_category=business_category,
            )
            content["image_url"] = img_url
        elif atype == "reel":
            try:
                vid_info = await generate_festival_asset_video(
                    fest_name=fest_name,
                    reel_content=content,
                    business_name=business_name,
                    business_category=business_category,
                )
                if vid_info.get("video_url"):
                    content["video_url"] = vid_info["video_url"]
                    content["video_provider"] = vid_info.get("video_provider", "runway")
                if vid_info.get("image_url"):
                    content["image_url"] = vid_info["image_url"]
            except Exception as reel_err:
                logger.warning(f"Runway festival reel generation fallback for {fest_name}: {reel_err}")


_festival_bg_tasks = set()


async def _run_festival_media_bg(
    db,
    campaign_id: str,
    business_id: str,
    fest_name: str,
) -> None:
    import copy
    try:
        campaign = await db["festival_campaigns"].find_one({"_id": ObjectId(campaign_id)})
        if not campaign:
            return
        business = await db["businesses"].find_one({"_id": ObjectId(business_id)}) if ObjectId.is_valid(business_id) else None
        biz_name = (business or {}).get("name", "Our Business")
        biz_cat = (business or {}).get("category", "Retail")

        assets = copy.deepcopy(campaign.get("assets") or [])
        await _attach_runway_media(
            assets,
            fest_name=fest_name,
            business_name=biz_name,
            business_category=biz_cat,
        )

        gen_content = copy.deepcopy(campaign.get("generated_content") or {})
        for a in assets:
            t = a.get("type")
            if t in ("reel", "post") and isinstance(a.get("content"), dict):
                gen_content[t] = a["content"]

        await db["festival_campaigns"].update_one(
            {"_id": ObjectId(campaign_id)},
            {
                "$set": {
                    "assets": assets,
                    "generated_content": gen_content,
                    "media_status": "completed",
                    "updated_at": datetime.now(timezone.utc),
                }
            },
        )
    except Exception as bg_err:
        logger.error(f"Festival background media task failed for {campaign_id}: {bg_err}")
        try:
            await db["festival_campaigns"].update_one(
                {"_id": ObjectId(campaign_id)},
                {"$set": {"media_status": "completed", "updated_at": datetime.now(timezone.utc)}},
            )
        except Exception:
            pass


def schedule_festival_media_generation(
    db,
    campaign_id: str,
    business_id: str,
    fest_name: str,
) -> None:
    """Starts async Runway media enrichment so festival endpoints return in ~2-4s without proxy timeouts."""
    import asyncio
    if not _runway_enabled():
        return
    task = asyncio.create_task(_run_festival_media_bg(db, campaign_id, business_id, fest_name))
    _festival_bg_tasks.add(task)
    task.add_done_callback(_festival_bg_tasks.discard)
