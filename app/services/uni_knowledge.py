"""
UNI AI Assistant Knowledge Base, Tier 1 Zero-Token Router, and Tier 2 Mini-RAG Selector.
Covers all User Panel pages, live credit costs from billing_config, and live user balance from MongoDB.
"""

import asyncio
import re
import time
from typing import Any, Dict, List, Optional
from bson import ObjectId

_CREDITS_PLAN_CACHE: Dict[str, tuple[float, Dict[str, Any]]] = {}
_CREDITS_PLAN_TTL = 60.0
_LAST_TOOL_CACHE: Dict[str, tuple[float, Dict[str, Any]]] = {}
_LAST_TOOL_TTL = 300.0


def remember_last_guide(user_id: str, guide: Dict[str, Any], session_id: Optional[str] = None) -> None:
    now = time.monotonic()
    exp = now + _LAST_TOOL_TTL
    _LAST_TOOL_CACHE[str(user_id)] = (exp, guide)
    if session_id:
        _LAST_TOOL_CACHE[f"{user_id}:{session_id}"] = (exp, guide)


def get_last_guide(user_id: str, session_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
    now = time.monotonic()
    if session_id:
        entry = _LAST_TOOL_CACHE.get(f"{user_id}:{session_id}")
        if entry and entry[0] > now:
            return entry[1]
    entry = _LAST_TOOL_CACHE.get(str(user_id))
    if entry and entry[0] > now:
        return entry[1]
    return None

from app.core.billing_config import (
    FEATURE_PRICING,
    NON_CREDIT_FEATURES,
    UNPRICED_FEATURES,
)


def _format_credit_label(pricing_key: Optional[str], fallback_note: str = "Free (0 Credits)") -> str:
    if not pricing_key:
        return fallback_note
    if pricing_key in FEATURE_PRICING:
        cost = FEATURE_PRICING[pricing_key]
        return f"{cost} Credits per use"
    if pricing_key in UNPRICED_FEATURES:
        return "Plan / custom studio credits (check AI Token & Credit Usage)"
    if pricing_key in NON_CREDIT_FEATURES:
        return "Included in plan (0 extra credits)"
    return fallback_note


PLATFORM_GUIDES: List[Dict[str, Any]] = [
    {
        "id": "dashboard",
        "name": "Dashboard",
        "route": "/dashboard",
        "pricing_key": None,
        "keywords": ["dashboard", "overview", "home", "summary", "recent activity"],
        "purpose": "Shows your business overview, quick-action cards (Post, Reel, AI Avatar), remaining credits, and recent activity.",
        "steps": [
            "Open Dashboard from the left sidebar (/dashboard).",
            "Check your active plan, credit balance, and quick-action cards.",
            "Click any quick-action card to jump directly to Post, Reel, or AI Avatar creation.",
        ],
    },
    {
        "id": "brand_kit",
        "name": "Brand Kit",
        "route": "/brand",
        "pricing_key": "company_brand_kit",
        "keywords": ["brand kit", "brandkit", "brand", "logo", "colors", "business profile", "products", "tagline"],
        "purpose": "Stores your business profile, logo, brand colors, target audience, and products so all AI tools match your brand.",
        "steps": [
            "Go to Brand Kit (/brand) from the left sidebar.",
            "Fill in your Business Name, Industry, Description, and Preferred Language.",
            "Upload your logo, pick brand colors, add products, and click Save.",
        ],
    },
    {
        "id": "ai_content",
        "name": "AI Content Generation",
        "route": "/content",
        "pricing_key": "ai_content",
        "keywords": ["content generation", "ai content", "caption", "copy", "text content", "blog", "ad copy"],
        "purpose": "Generates marketing captions, product copy, ad text, and image-backed content tailored to your brand.",
        "steps": [
            "Open AI Content Generation (/content) from the left sidebar.",
            "Select the content type, target platform, tone, and enter your topic.",
            "Click Generate to create ready-to-use copy and download or copy it.",
        ],
    },
    {
        "id": "create_reel",
        "name": "Create Reel",
        "route": "/create/reel",
        "pricing_key": "ai_reel",
        "keywords": ["reel", "reels", "short video", "chhota video", "video script", "create reel", "video"],
        "purpose": "Creates viral short video / Instagram Reel scripts, 0-3s hooks, scene breakdowns, voiceovers, and reel assets.",
        "steps": [
            "Open Create Reel (/create/reel) from the left sidebar.",
            "Enter your product/topic, select tone, language, and target style.",
            "Click Generate Reel to get the script, scenes, and video output.",
        ],
    },
    {
        "id": "ai_post",
        "name": "AI Post Maker",
        "route": "/ai-post",
        "pricing_key": "ai_post",
        "keywords": ["post", "posts", "ai post", "post maker", "poster", "banner", "flyer", "graphic", "social post"],
        "purpose": "Designs branded social media posts, posters, banners, and flyers with AI images, headlines, captions, and hashtags.",
        "steps": [
            "Open AI Post Maker (/ai-post) from the left sidebar.",
            "Choose platform (Instagram/Facebook/LinkedIn), enter your offer or topic, and pick style/tone.",
            "Click Generate Post, preview the graphic + caption, then download or publish.",
        ],
    },
    {
        "id": "ai_calendar",
        "name": "AI Calendar",
        "route": "/ai-calendar",
        "pricing_key": "social_media_calendar",
        "keywords": ["calendar", "ai calendar", "schedule", "content calendar", "monthly plan", "planner"],
        "purpose": "Builds an automated multi-day social media content calendar with daily post ideas and scheduled slots.",
        "steps": [
            "Open AI Calendar (/ai-calendar) from the left sidebar.",
            "Select your campaign duration, platforms, and business goals.",
            "Generate the calendar and review or schedule posts on each date.",
        ],
    },
    {
        "id": "ai_avatar_photoshoot",
        "name": "AI Avatar Photoshoot",
        "route": "/ai-photoshoot/avatar",
        "pricing_key": "ai_avatar",
        "keywords": ["avatar", "ai avatar", "avatar photoshoot", "model", "human model", "face", "photoshoot"],
        "purpose": "Generates realistic AI human model / avatar photoshoots wearing or showcasing your brand style.",
        "steps": [
            "Open AI Avatar Photoshoot (/ai-photoshoot/avatar) from the left sidebar.",
            "Upload your reference photo or choose an avatar preset, outfit, and background.",
            "Click Generate to render studio-quality AI avatar images.",
        ],
    },
    {
        "id": "ai_product_photoshoot",
        "name": "AI Product Photography",
        "route": "/ai-photoshoot/product",
        "pricing_key": "ai_photoshoot",
        "keywords": ["product photo", "product photography", "photoshoot", "studio photo", "studio look", "ecommerce photo", "4k studio"],
        "purpose": "Turns plain product photos into studio-grade e-commerce and lifestyle product photography.",
        "steps": [
            "Open AI Product Photography (/ai-photoshoot/product) from the left sidebar.",
            "Upload a clean photo of your product and choose a studio scene/background.",
            "Click Generate to download high-resolution product shots.",
        ],
    },
    {
        "id": "website_builder",
        "name": "Website Builder",
        "route": "/website-builder",
        "pricing_key": "website_builder",
        "keywords": ["website", "website builder", "landing page", "site", "web page", "storefront", "dukaan"],
        "purpose": "Builds and previews a complete AI-generated business website or landing page from your business details.",
        "steps": [
            "Open Website Builder (/website-builder) from the left sidebar.",
            "Enter your business name, services/products, theme style, and contact details.",
            "Click Generate Website to preview, edit sections, and publish.",
        ],
    },
    {
        "id": "ppt_maker",
        "name": "PPT Maker",
        "route": "/ppt-maker",
        "pricing_key": "ai_content",
        "keywords": ["ppt", "presentation", "slides", "deck", "pitch deck", "powerpoint", "ppt maker"],
        "purpose": "Creates structured business presentations and pitch decks with slide-by-slide content.",
        "steps": [
            "Open PPT Maker (/ppt-maker) from the left sidebar.",
            "Enter your presentation topic, audience, and number of slides.",
            "Click Generate to review slides and export your presentation.",
        ],
    },
    {
        "id": "festivals",
        "name": "Festival Engine",
        "route": "/festivals",
        "pricing_key": "indian_festival_engine",
        "keywords": ["festival", "festive", "diwali", "holi", "eid", "navratri", "rakhi", "christmas", "festival photo", "festival post"],
        "purpose": "Generates Indian festival greetings, festive offer creatives, captions, and campaign ideas for upcoming festivals.",
        "steps": [
            "Open Festival Engine (/festivals) from the left sidebar.",
            "Pick an upcoming Indian festival (e.g. Diwali, Holi, Navratri, Eid) and your offer.",
            "Click Generate to create ready-to-share festival posters and captions.",
        ],
    },
    {
        "id": "influencers",
        "name": "Influencers",
        "route": "/influencers",
        "pricing_key": "premium_influencer_marketing",
        "keywords": ["influencer", "influencers", "creator", "creators", "collab", "collaboration"],
        "purpose": "Lets you discover and connect with creators/influencers for brand collaborations and promotions.",
        "steps": [
            "Open Influencers (/influencers) from the left sidebar.",
            "Browse creators by niche, followers, or platform.",
            "Select matching creators to send collaboration requests.",
        ],
    },
    {
        "id": "uni_ai",
        "name": "UNI AI Assistant",
        "route": "/uni-ai",
        "pricing_key": "uni_ai",
        "keywords": ["uni ai", "assistant", "chatbot", "co-pilot"],
        "purpose": "Your Hinglish/Hindi/English AI business & marketing co-pilot for strategies, content generation, credits, and platform guidance.",
        "steps": [
            "Open UNI AI (/uni-ai) from the left sidebar.",
            "Type your request in Hindi, Hinglish, or English (e.g. ask for posts, reels, credits, or tool steps).",
            "Use the generated cards or click tool buttons to jump directly to any feature.",
        ],
    },
    {
        "id": "social_overview",
        "name": "Social Platforms Overview",
        "route": "/social-platforms",
        "pricing_key": None,
        "keywords": ["social platform", "social platforms", "connect social", "social media", "social overview"],
        "purpose": "Central hub to connect and manage your Instagram, Facebook, and LinkedIn business accounts.",
        "steps": [
            "Open Social Platforms → Overview (/social-platforms) from the left sidebar.",
            "Click Connect on Instagram, Facebook, or LinkedIn.",
            "Authorize your account to enable direct publishing and insights.",
        ],
    },
    {
        "id": "social_instagram",
        "name": "Instagram",
        "route": "/social-platforms/instagram",
        "pricing_key": "instagram_dm_ai",
        "keywords": ["instagram", "insta", "ig", "dm", "instagram dm"],
        "purpose": "Manages your connected Instagram account, posts/reels publishing, and Instagram DM automation.",
        "steps": [
            "Open Social Platforms → Instagram (/social-platforms/instagram).",
            "Connect your Instagram Business account if not connected.",
            "Publish posts/reels or configure automated DM replies.",
        ],
    },
    {
        "id": "social_facebook",
        "name": "Facebook",
        "route": "/social-platforms/facebook",
        "pricing_key": None,
        "keywords": ["facebook", "fb", "facebook page"],
        "purpose": "Manages your connected Facebook Page for publishing posts and tracking page activity.",
        "steps": [
            "Open Social Platforms → Facebook (/social-platforms/facebook).",
            "Connect your Facebook Page and grant publishing permissions.",
            "Schedule or publish creatives directly to your page.",
        ],
    },
    {
        "id": "social_linkedin",
        "name": "LinkedIn",
        "route": "/social-platforms/linkedin",
        "pricing_key": None,
        "keywords": ["linkedin", "b2b post"],
        "purpose": "Manages your connected LinkedIn profile or company page for B2B posts and updates.",
        "steps": [
            "Open Social Platforms → LinkedIn (/social-platforms/linkedin).",
            "Connect your LinkedIn account.",
            "Publish professional posts and thought-leadership updates.",
        ],
    },
    {
        "id": "analytics",
        "name": "Analytics",
        "route": "/analytics",
        "pricing_key": "business_analytics",
        "keywords": ["analytics", "insights", "performance", "metrics", "stats", "reach", "engagement"],
        "purpose": "Shows campaign performance, engagement trends, and content analytics across your channels.",
        "steps": [
            "Open Analytics (/analytics) from the left sidebar.",
            "Filter by date range or platform to inspect reach, engagement, and conversions.",
        ],
    },
    {
        "id": "subscription_plans",
        "name": "Plans & Subscription",
        "route": "/subscription",
        "pricing_key": None,
        "keywords": ["plan", "plans", "subscription", "upgrade", "pricing", "package", "buy credits"],
        "purpose": "Displays available DhandaGrow subscription plans (Free, Starter, Pro, Business), pricing, and upgrade options.",
        "steps": [
            "Open Plans (/subscription) from the left sidebar.",
            "Compare monthly/yearly plan credits and included features.",
            "Click Upgrade / Subscribe to activate a plan.",
        ],
    },
    {
        "id": "subscription_transactions",
        "name": "Transaction & AutoPay Report",
        "route": "/subscription/transactions",
        "pricing_key": None,
        "keywords": ["transaction", "transactions", "invoice", "receipt", "payment", "autopay", "billing history"],
        "purpose": "Shows your payment history, invoices/receipts, and AutoPay status.",
        "steps": [
            "Open Transaction & AutoPay Report (/subscription/transactions) from the left sidebar.",
            "View past payments, GST details, and download invoices.",
        ],
    },
    {
        "id": "subscription_credits",
        "name": "AI Token & Credit Usage",
        "route": "/subscription/credits",
        "pricing_key": None,
        "keywords": ["credit usage", "token usage", "credit history", "tokens used", "credits left", "credit balance"],
        "purpose": "Shows your remaining AI credits and a detailed ledger of credits spent per feature.",
        "steps": [
            "Open AI Token & Credit Usage (/subscription/credits) from the left sidebar.",
            "Check your available credit balance and per-tool credit deductions.",
        ],
    },
    {
        "id": "support",
        "name": "Support",
        "route": "/support",
        "pricing_key": "premium_customer_support",
        "keywords": ["support", "help", "ticket", "issue", "complaint", "contact support", "help center"],
        "purpose": "Lets you raise support tickets, chat with the support team, or ask Help Center FAQs.",
        "steps": [
            "Open Support (/support) from the left sidebar.",
            "Describe your issue or select a category and submit a ticket.",
            "Track replies and ticket status from the same page.",
        ],
    },
    {
        "id": "notifications",
        "name": "Notifications",
        "route": "/notifications",
        "pricing_key": None,
        "keywords": ["notification", "notifications", "alerts", "updates"],
        "purpose": "Displays system alerts, credit updates, campaign reminders, and support notifications.",
        "steps": [
            "Open Notifications (/notifications) from the left sidebar.",
            "Read unread alerts or mark notifications as read.",
        ],
    },
    {
        "id": "settings",
        "name": "Settings",
        "route": "/settings",
        "pricing_key": None,
        "keywords": ["settings", "account settings", "password", "profile settings", "preferences"],
        "purpose": "Manages your account profile, security/password, and app preferences.",
        "steps": [
            "Open Settings (/settings) from the left sidebar.",
            "Update your profile details, theme/language preferences, or password.",
        ],
    },
]


async def get_user_credits_and_plan(db, user_id: str) -> Dict[str, Any]:
    """Reads live credits & plan via CreditService (same source as /api/v1/credits/me) with short cache."""
    uid = str(user_id)
    now = time.monotonic()
    cached = _CREDITS_PLAN_CACHE.get(uid)
    if cached and cached[0] > now:
        return cached[1]

    credits_val = 0
    plan_name = "FREE"
    try:
        from app.services.credit_service import CreditService
        owner_id, member_doc = await CreditService._resolve_credit_actor(db, uid)
        sub = await CreditService.get_or_create_subscription(db, owner_id)
        if isinstance(sub, dict):
            owner_rem = int(sub.get("credits_remaining") or 0)
            plan_name = str(sub.get("plan") or "FREE")
            if member_doc:
                alloc = int(member_doc.get("allocated_credits") or 0)
                used = int(member_doc.get("used_credits") or 0)
                credits_val = min(max(0, alloc - used), owner_rem)
            else:
                credits_val = owner_rem
    except Exception:
        pass

    result = {"credits": credits_val, "plan": plan_name}
    _CREDITS_PLAN_CACHE[uid] = (now + 15.0, result)
    return result


def match_guides(command: str, max_chunks: int = 2) -> List[Dict[str, Any]]:
    """Lightweight keyword Mini-RAG selector: returns top matching platform guides."""
    q = (command or "").lower().strip()
    if not q:
        return []
    scored: List[tuple[int, Dict[str, Any]]] = []
    for g in PLATFORM_GUIDES:
        score = 0
        for kw in g["keywords"]:
            if kw in q:
                # Longer/exact phrase matches score higher
                score += len(kw.split()) * 2 + (1 if len(kw) >= 6 else 0)
        if score > 0:
            scored.append((score, g))
    scored.sort(key=lambda item: item[0], reverse=True)
    return [g for _, g in scored[:max_chunks]]


def build_minirag_context(command: str, credits_info: Dict[str, Any]) -> str:
    """Builds compact (~120-180 token) Mini-RAG context for Tier 2 LLM calls."""
    matched = match_guides(command, max_chunks=2)
    lines = [
        f"User Live Account: Plan={credits_info.get('plan', 'Free')}, Remaining Credits={credits_info.get('credits', 0)}."
    ]
    if matched:
        lines.append("Relevant DhandaGrow Pages & Live Credit Costs:")
        for g in matched:
            cost_str = _format_credit_label(g.get("pricing_key"))
            steps_str = " -> ".join(g["steps"])
            lines.append(
                f"- {g['name']} (route: {g['route']} | cost: {cost_str}): {g['purpose']} Steps: {steps_str}"
            )
    else:
        lines.append(
            "Key Tool Credit Costs: AI Post=20 credits, AI Reel=40 credits, AI Content/Caption=3 credits, "
            "Festival Engine=3 credits, AI Calendar=5 credits, Website Builder=15 credits."
        )
    return "\n".join(lines)


def _is_english_pref(language: str) -> bool:
    return (language or "").strip().lower().startswith("en")


async def try_tier1_instant_response(
    db,
    user_id: str,
    command: str,
    language: str = "Hinglish",
    session_id: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """
    Tier 1 Zero-Token Router (0 OpenAI tokens, <20ms):
    1. Live user credits / plan balance queries
    2. Feature credit / token cost queries
    3. Direct platform step-by-step process / navigation queries (when NOT asking to generate creative content)
    """
    q = (command or "").lower().strip()
    if not q:
        return None

    is_en = _is_english_pref(language)

    # 0. Instant Greeting (0 tokens)
    clean_greeting = re.sub(r"[^\w\s]", "", q).strip()
    if clean_greeting in {
        "hi", "hello", "hey", "hlo", "helo", "namaste", "namaskar",
        "good morning", "good afternoon", "good evening", "hi uni", "hello uni",
    }:
        msg = (
            "Hello! I'm UNI AI Assistant. How can I help you with your business growth, marketing, credits, or DhandaGrow tools today?"
            if is_en
            else "Namaste! Main UNI AI Assistant hoon. Batayein main aapke business growth, marketing, credits ya DhandaGrow tools me kaise madad kar sakta hoon?"
        )
        return {
            "success": True,
            "action": "chat",
            "message": msg,
            "data": {"tier": "tier1_zero_token"},
        }

    # 0b. Strict Domain Guard (0 tokens): Refuse coding/programming/general off-topic immediately
    allowed_code_terms = ("coupon code", "promo code", "discount code", "referral code", "qr code")
    off_topic_keywords = (
        "python", "पाइथन", "javascript", "typescript", "java ", "c++", "c#", "golang", "rust ",
        "html", "css", "sql", "react", "angular", "vue", "node.js", "nodejs", "django", "flask",
        "write code", "give me code", "code for", "coding", "programming", "कोड", "प्रोग्रामिंग",
        "algorithm", "binary search", "linked list", "fibonacci", "factorial", "sorting",
        "adding two numbers", "two numbers", "hello world", "debug", "compiler",
        "cricket", "ipl ", "movie", "movies", "song", "songs", "recipe", "weather", "politics",
        "homework", "essay on", "math problem", "solve equation", "history of india",
    )
    has_allowed_code = any(ac in q for ac in allowed_code_terms)
    is_off_topic = (
        not has_allowed_code
        and any(ot in q for ot in off_topic_keywords)
        and not any(bk in q for bk in ("website builder", "dhandagrow", "marketing", "business", "brand", "instagram", "reel", "post"))
    )
    if is_off_topic:
        refusal = (
            "Sorry, I can only help with DhandaGrow tools, credits, business growth, and marketing queries."
            if is_en
            else "Sorry, main sirf DhandaGrow tools, credits, business growth aur marketing related queries me hi madad kar sakta hoon."
        )
        return {
            "success": True,
            "action": "chat",
            "message": refusal,
            "data": {"tier": "tier1_off_topic_guard"},
        }

    # Creative/strategy words mean user wants LLM generation/advice, not just a static guide
    creative_signals = (
        "idea", "ideas", "script", "caption", "hashtag", "strategy", "marketing plan", "campaign plan",
        "suggest", "advice", "tips", "likh", "banao for", "bana do", "generate",
        "diwali sale", "holi sale", "competitor", "audit", "swot", "why ",
        "sales", "sale ", "boost", "badha", "grow", "growth", "increase", "leads",
        "followers", "engagement", "marketing", "reach", "traffic", "promote", "promotion",
    )
    wants_creative = any(sig in q for sig in creative_signals)

    cost_words = (
        "kitne credit", "kitna credit", "kitne token", "kitna token", "credit lag", "token lag",
        "cost", "price", "pricing", "charge", "khtm honge", "khatam honge", "kharch", "kharcha",
        "paise", "katega", "kat te", "katte", "kitna lgega", "kitne lgenge", "fee"
    )
    explicit_cost_verbs = (
        "credit lag", "token lag", "lagte", "lagenge", "lagega", "lgega", "lgenge",
        "cost", "price", "charge", "khtm honge", "khatam honge", "kharch", "kharcha",
        "paise", "katega", "kat te", "katte", "fee"
    )
    balance_words = (
        "mere credit", "my credit", "kitne bache", "kitna bacha", "credit bache", "credits bache",
        "credits left", "credit left", "kitne left", "left hai", "bache hai", "bacha hai",
        "mere pass", "mere paas", "balance", "remaining credit", "available credit",
        "mera plan", "my plan", "current plan", "credits check"
    )
    process_words = (
        "process", "kaise banau", "kaise banae", "kaise banaye", "kaise bnega", "kaise banega",
        "kaise kru", "kaise karu", "kaise kare", "kaise use", "kaise hota", "how to", "steps", "step",
        "tareeka", "kahan milega", "kahan hai", "kaha se", "where is", "guide", "sikhao", "batao kaise", "open "
    )

    matched_guides = match_guides(q, max_chunks=2)
    followup_words = ("isme", "iske", "is par", "is tool", "usme", "uske", "this", "that", "it ")
    if matched_guides:
        remember_last_guide(user_id, matched_guides[0], session_id)
    elif any(fw in q for fw in followup_words):
        last_g = get_last_guide(user_id, session_id)
        if last_g:
            matched_guides = [last_g]

    asks_cost = any(w in q for w in cost_words)
    has_explicit_cost_verb = any(w in q for w in explicit_cost_verbs)
    asks_balance = any(w in q for w in balance_words)
    asks_process = any(w in q for w in process_words)

    # 1. Live User Credits / Plan Balance (0 tokens)
    if asks_balance and not has_explicit_cost_verb and not asks_process:
        info = await get_user_credits_and_plan(db, user_id)
        credits_val = info["credits"]
        plan_val = info["plan"]
        msg = (
            f"You have **{credits_val} AI Credits** remaining (Plan: **{plan_val}**)."
            if is_en
            else f"Aapke paas **{credits_val} AI Credits** bache hain (Plan: **{plan_val}**)."
        )
        return {
            "success": True,
            "action": "chat",
            "message": msg,
            "navigate_to": "/subscription/credits",
            "action_label": "Open Credit Usage",
            "data": {
                "navigate_to": "/subscription/credits",
                "action_label": "Open Credit Usage",
                "credits": credits_val,
                "plan": plan_val,
                "tier": "tier1_zero_token",
            },
        }

    # 2. Feature Credit / Token Cost Query ONLY (0 tokens, no process unless asked)
    if asks_cost and not wants_creative:
        if matched_guides and matched_guides[0].get("pricing_key"):
            g = matched_guides[0]
            cost_str = _format_credit_label(g.get("pricing_key"))
            if asks_process:
                steps_md = "\n".join(f"{i+1}. {s}" for i, s in enumerate(g["steps"]))
                msg = (
                    f"**{g['name']}:** {cost_str}\n\n{steps_md}"
                    if is_en
                    else f"**{g['name']}:** {cost_str}\n\n{steps_md}"
                )
            else:
                if g.get("pricing_key") in UNPRICED_FEATURES or g.get("pricing_key") in NON_CREDIT_FEATURES:
                    msg = f"**{g['name']}:** {cost_str}."
                else:
                    msg = (
                        f"**{g['name']}** costs **{cost_str}**."
                        if is_en
                        else f"**{g['name']}** me **{cost_str}** lagte hain."
                    )
            return {
                "success": True,
                "action": "chat",
                "message": msg,
                "navigate_to": g["route"],
                "action_label": f"Open {g['name']}",
                "data": {
                    "navigate_to": g["route"],
                    "action_label": f"Open {g['name']}",
                    "cost": cost_str,
                    "tier": "tier1_zero_token",
                },
            }

        info = await get_user_credits_and_plan(db, user_id)

        # General feature pricing summary if no single feature named
        msg = (
            f"- **AI Post Maker:** {FEATURE_PRICING.get('ai_post', 20)} Credits\n"
            f"- **Create Reel:** {FEATURE_PRICING.get('ai_reel', 40)} Credits\n"
            f"- **AI Content / Caption / PPT:** {FEATURE_PRICING.get('ai_content', 3)} Credits\n"
            f"- **Festival Engine:** {FEATURE_PRICING.get('indian_festival_engine', 3)} Credits\n"
            f"- **AI Calendar:** {FEATURE_PRICING.get('social_media_calendar', 5)} Credits\n"
            f"- **Website Builder:** {FEATURE_PRICING.get('website_builder', 15)} Credits"
        )
        return {
            "success": True,
            "action": "chat",
            "message": msg,
            "navigate_to": "/subscription/credits",
            "action_label": "View Credit Usage",
            "data": {
                "navigate_to": "/subscription/credits",
                "action_label": "View Credit Usage",
                "tier": "tier1_zero_token",
            },
        }

    # 3. Direct Step-by-Step Platform Process ONLY (0 tokens, no extra cost/intro)
    if asks_process and matched_guides and not wants_creative:
        g = matched_guides[0]
        steps_md = "\n".join(f"{i+1}. {s}" for i, s in enumerate(g["steps"]))
        return {
            "success": True,
            "action": "chat",
            "message": f"**{g['name']} Process:**\n{steps_md}",
            "navigate_to": g["route"],
            "action_label": f"Open {g['name']}",
            "data": {
                "navigate_to": g["route"],
                "action_label": f"Open {g['name']}",
                "tier": "tier1_zero_token",
            },
        }

    return None
