import difflib
import json
import logging
import random
import re
from typing import Any, Dict, List, Optional, Tuple

from app.ai.factory import AIProviderFactory

_log = logging.getLogger(__name__)

_LANG_LABELS = {
    "en": "English",
    "hinglish": "Hinglish (warm friendly conversational Hindi-English in Roman script)",
    "hi": "Hindi (warm, polite Devanagari script)",
}

# Rich fallback variations per step goal so even offline/fallback turns never repeat verbatim
_STEP_FALLBACK_VARIANTS: Dict[str, Dict[str, List[str]]] = {
    "initial_greeting": {
        "en": [
            "Hey there! Welcome to DhandhaGrow Website Builder. Tell me a bit about your business — what kind of business do you run and what do you offer?",
            "Hi! Excited to help you launch your website today. What type of business or shop do you have, and what products or services do you provide?",
            "Hello! Let's build something great together. Could you share what your business does and the main items or services you offer?",
        ],
        "hinglish": [
            "Namaste! DhandhaGrow Website Builder mein aapka swagat hai. Batayein aap kis type ka business chalate hain aur kya products ya services dete hain?",
            "Hello ji! Chaliye aapke liye ek shaandar website banate hain. Aap apna business category aur main products ya services share karenge?",
            "Hi! Aapke business ke liye mast website ready karne ke liye main taiyaar hoon. Bas batayein aapka business kis cheez ka hai aur aap kya offer karte hain?",
        ],
        "hi": [
            "नमस्ते! DhandhaGrow वेबसाइट बिल्डर में आपका स्वागत है। कृपया बताएं कि आप किस प्रकार का व्यवसाय चलाते हैं और कौन-से उत्पाद या सेवाएँ देते हैं?",
            "हैलो! चलिए आज आपके व्यवसाय के लिए एक शानदार वेबसाइट बनाते हैं। आपका बिज़नेस किस श्रेणी का है और आप मुख्य रूप से क्या प्रदान करते हैं?",
            "नमस्कार! आपकी मदद करके खुशी होगी। कृपया बताएं कि आपकी दुकान या व्यवसाय किस बारे में है और आप क्या सेवाएँ या उत्पाद देते हैं?",
        ],
    },
    "ask_category": {
        "en": [
            "I'd love to get this just right for you! Could you tell me what type of business you run — like a cafe, boutique, clinic, gym, salon, or stationery store?",
            "Sure! To tailor your site properly, what kind of business is this? For example: restaurant, clothing store, coaching center, or electronics shop.",
            "Let's start with your business niche so I can design the right layout for you. What type of business or service do you run?",
        ],
        "hinglish": [
            "Bilkul! Aapki website ko perfect banane ke liye bas batayein aapka business kis type ka hai — jaise cafe, boutique, salon, gym, clinic ya kirana store?",
            "Zaroor! Sahi design choose karne ke liye batayein aap kis tarah ka business chalate hain? Jaise restaurant, clothing shop, academy ya real estate.",
            "Chaliye shuru karte hain — aapka business kis category mein aata hai aur customers ko aap kya provide karte hain?",
        ],
        "hi": [
            "बिल्कुल! सही डिज़ाइन बनाने के लिए कृपया बताएं कि आप किस तरह का व्यवसाय चलाते हैं — जैसे कैफे, बुटीक, क्लीनिक, जिम या सैलून?",
            "ज़रूर! आपकी वेबसाइट को बेहतर बनाने के लिए बताएं कि आपकी दुकान या बिज़नेस किस श्रेणी का है?",
            "आइए शुरुआत करते हैं — आपका व्यवसाय किस क्षेत्र से जुड़ा है और आप ग्राहकों को क्या सेवाएं देते हैं?",
        ],
    },
    "ask_name": {
        "en": [
            "Awesome! What name would you like displayed on your website?",
            "Sounds great! What's the name of your shop, brand, or business?",
            "Got it! Now tell me the business or brand name we should showcase at the top of your site.",
        ],
        "hinglish": [
            "Bahut badiya! Ab apni dukaan ya brand ka naam batayein jo website par dikhana hai?",
            "Mast! Aapke business ya shop ka naam kya rakhein website par?",
            "Samajh gaya! Ab bas apna business ya brand name bata dijiye taaki main usse website pe highlight kar sakun.",
        ],
        "hi": [
            "बहुत बढ़िया! अब अपनी दुकान या ब्रांड का नाम बताएं जिसे वेबसाइट पर दिखाना है?",
            "शानदार! आपके व्यवसाय या दुकान का क्या नाम है?",
            "समझ गया! कृपया अपने ब्रांड या व्यवसाय का नाम बताएं ताकि हम उसे वेबसाइट पर प्रमुखता से दिखा सकें।",
        ],
    },
    "ask_name_retry": {
        "en": [
            "Could you share just the brand or shop name you'd like shown on the website?",
            "I want to make sure your brand name looks crisp — what exact name should I put on the header?",
            "Please type the name of your business or store so I can personalize the site for you.",
        ],
        "hinglish": [
            "Kripya apni shop ya brand ka exact naam likh kar batayein jo website ke header pe dikhega.",
            "Taaki website bilkul sahi bane, bas apni dukaan ya company ka naam bata dijiye!",
            "Ek baar apna business name clear share kar dein, jaise 'Sharma Bakery' ya 'Urban Fit'.",
        ],
        "hi": [
            "कृपया अपनी दुकान या ब्रांड का सही नाम लिखकर बताएं जो वेबसाइट पर दिखाया जाएगा।",
            "वेबसाइट को सही तरीके से सजाने के लिए बस अपने व्यवसाय का नाम साझा करें।",
            "एक बार अपने ब्रांड या दुकान का नाम स्पष्ट लिख दें, ताकि मैं आगे बढ़ सकूं।",
        ],
    },
    "pause_listen": {
        "en": [
            "Of course, I'm listening! Tell me what you'd like to change or add before we move ahead.",
            "Sure thing, let's pause right here — what update or details would you like me to note?",
        ],
        "hinglish": [
            "Haanji bilkul, main dhyan se sun raha hoon! Batayein aapko kya change ya add karna hai?",
            "Bilkul rukiye, bataiye main aapki kaise madad karun — naam, details ya kuch aur update karna hai?",
        ],
        "hi": [
            "जी बिल्कुल, मैं ध्यान से सुन रहा हूँ! बताइए आपको क्या बदलाव या नई जानकारी जोड़नी है?",
            "ज़रूर, बताइए क्या सुधार करना है या आप क्या बदलवाना चाहते हैं?",
        ],
    },
}


def _normalize(text: str) -> str:
    cleaned = re.sub(r"[^\w\s]", " ", (text or "").lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def _similarity(a: str, b: str) -> float:
    na, nb = _normalize(a), _normalize(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    return difflib.SequenceMatcher(None, na, nb).ratio()


class WebsiteChatAssistant:
    """
    Conversational friendliness + anti-repetition engine for Website Builder.
    Ensures every user query receives a warm, helpful response and repeated queries
    receive freshly worded, context-adapted responses instead of identical boilerplate.
    """

    @staticmethod
    def get_conversation_context(messages: Optional[List[Dict[str, Any]]], current_user_msg: str) -> Dict[str, Any]:
        msgs = messages or []
        norm_curr = _normalize(current_user_msg)
        prior_user_msgs = [m.get("content", "") for m in msgs if m.get("role") == "user"]
        # Count previous matching user queries (exclude current if already appended)
        matches = 0
        for prev in prior_user_msgs:
            if norm_curr and _similarity(norm_curr, prev) >= 0.86:
                matches += 1
        # If process_chat already appended current_user_msg right before calling us, subtract 1
        if prior_user_msgs and norm_curr and _normalize(prior_user_msgs[-1]) == norm_curr:
            matches = max(0, matches - 1)

        recent_ai = [
            str(m.get("content", "")).strip()
            for m in msgs
            if m.get("role") == "ai" and str(m.get("content", "")).strip()
        ][-5:]

        return {
            "is_repeat_query": matches >= 1,
            "repeat_count": matches,
            "recent_ai_replies": recent_ai,
            "turn_count": len(prior_user_msgs),
        }

    @staticmethod
    def classify_conversational_intent(message: str, step: str, collected_data: Optional[Dict[str, Any]] = None) -> Optional[str]:
        """
        Detects when the user is chatting/asking a general question/thanking rather than giving a raw field value.
        Returns: 'greeting' | 'question_help' | 'thanks_ack' | None
        """
        msg = (message or "").strip()
        low = msg.lower()
        if not low:
            return None

        greet_words = {
            "hi", "hii", "hiii", "hello", "helo", "hey", "hlo", "namaste", "namaskar",
            "good morning", "good afternoon", "good evening", "kya haal", "kaise ho", "how are you",
        }
        norm_low = re.sub(r"[^\w\s]", "", low).strip()
        if norm_low in greet_words or re.match(r"^(hi+|hello+|hey+|namaste)\b[\s!,.?]*$", low):
            return "greeting"

        thanks_words = {
            "thanks", "thank you", "thx", "ty", "shukriya", "dhanyawad", "ok", "okay",
            "great", "nice", "awesome", "cool", "accha", "badiya", "badhiya", "mast", "sahi hai",
        }
        if norm_low in thanks_words:
            # In confirmation or generated steps, "ok/great" shouldn't swallow confirm keywords like "yes/banao"
            if step not in ("confirmation", "logo_check", "design_choice"):
                return "thanks_ack"

        # Pause / interrupt phrases (e.g., "nhi nhi suno", "wait", "ruko", "ek minute")
        pause_phrases = [
            "suno", "nhi nhi", "nahi nahi", "wait", "ruko", "ruk ja", "ruk jao",
            "ek minute", "1 minute", "hold on", "stop", "listen", "meri baat suno", "baat suno",
        ]
        if any(p in norm_low for p in pause_phrases) and len(norm_low.split()) <= 8:
            if not any(b in norm_low for b in ["build", "banao", "bana do", "recommend", "template"]):
                return "pause_listen"

        # Help / capability / process questions (must NOT swallow statements like "I sell cakes?")
        question_triggers = [
            "how does this work", "how it works", "what can you do", "what can you build",
            "kya kya", "kaise kaam", "kaise banega", "kaise banaye", "samajh nahi", "samajh nhi",
            "help me", "can you explain", "tell me more", "what details", "kya details",
            "kitna time", "kitne paise", "how much", "credits", "whatsapp", "publish", "domain",
            "who are you", "tum kaun ho", "aap kaun", "kya feature", "features kya",
        ]
        if any(q in low for q in question_triggers):
            return "question_help"

        if msg.endswith("?") and len(msg.split()) >= 3:
            # Avoid misclassifying explicit business info like "Do you build cafe websites?" -> still a question!
            if not any(p in low for p in ["my business is", "shop name is", "we sell", "hum bechte"]):
                return "question_help"

        return None

    @staticmethod
    def _pick_non_duplicate_fallback(
        step_key: str,
        lang: str,
        default_text: str,
        recent_ai_replies: List[str],
        repeat_count: int = 0,
        collected_data: Optional[Dict[str, Any]] = None,
    ) -> str:
        pool = list(_STEP_FALLBACK_VARIANTS.get(step_key, {}).get(lang, []))
        if default_text and default_text not in pool:
            pool.insert(0, default_text)

        # Pick one not recently sent
        for candidate in pool:
            if not any(_similarity(candidate, prev) >= 0.78 for prev in recent_ai_replies[-3:]):
                if repeat_count >= 1 and candidate == default_text:
                    continue
                return candidate

        # If all pool items were used or default matched, lightly vary framing
        name = (collected_data or {}).get("Business Name")
        cat = (collected_data or {}).get("Business Category")
        if lang == "hinglish":
            prefixes = [
                "Bilkul dost! ",
                "Zaroor, main madad karne ke liye yahin hoon! ",
                f"Haanji{f' ({name})' if name else ''}, ",
            ]
        elif lang == "hi":
            prefixes = [
                "बिल्कुल! ",
                "ज़रूर, मैं आपकी मदद के लिए तैयार हूँ! ",
                f"जी हाँ{f' ({name})' if name else ''}, ",
            ]
        else:
            prefixes = [
                "Of course! ",
                "Happy to help with that — ",
                f"Sure thing{f' for {name}' if name else ''}! ",
            ]
        chosen_prefix = prefixes[repeat_count % len(prefixes)]
        base = pool[-1] if pool else default_text
        if not base.lower().startswith(chosen_prefix.strip().lower()[:6]):
            return f"{chosen_prefix}{base}"
        return base

    @staticmethod
    async def craft_reply(
        *,
        session: Any,
        user_message: str,
        base_reply: str,
        step_key: str,
        step_goal: str,
        lang: str = "en",
        use_llm: bool = True,
    ) -> str:
        """
        Makes every reply warm, conversational, and adaptive.
        Guarantees that repeated or near-identical user queries receive a freshly phrased,
        modified helpful reply rather than repeating the exact same response.
        """
        msgs = getattr(session, "messages", []) or []
        collected = getattr(session, "collected_data", {}) or {}
        ctx = WebsiteChatAssistant.get_conversation_context(msgs, user_message)
        recent_ai = ctx["recent_ai_replies"]
        is_repeat = ctx["is_repeat_query"]
        repeat_count = ctx["repeat_count"]

        already_similar_to_recent = any(_similarity(base_reply, prev) >= 0.72 for prev in recent_ai[-3:])

        if not use_llm and not is_repeat and not already_similar_to_recent:
            return base_reply

        try:
            ai = AIProviderFactory.get_provider(preferred="openai", tier="fast")
            lang_desc = _LANG_LABELS.get(lang, "English")
            safe_ctx = {
                k: collected.get(k)
                for k in ["Business Category", "Business Name", "Products/Services", "Location", "selected_template_name", "onboarding_step"]
                if collected.get(k)
            }
            repeat_note = ""
            if is_repeat or already_similar_to_recent:
                repeat_note = (
                    f"IMPORTANT: The user repeated this query (repeat #{repeat_count + 1}) or a similar response was just sent. "
                    "You MUST write a noticeably modified, fresh, friendly variation! Acknowledge gently, vary phrasing, structure, "
                    "and give a helpful concrete example or next tip instead of repeating previous replies."
                )

            prompt = f"""Write the next friendly chat response for our AI Website Builder assistant.

LANGUAGE: {lang_desc}
USER MESSAGE: {json.dumps(user_message, ensure_ascii=False)}
WHAT WE ALREADY KNOW: {json.dumps(safe_ctx, ensure_ascii=False)}
STEP GOAL TO CONVEY ACCURATELY: {step_goal}
REFERENCE FACTS / BASE MESSAGE: {json.dumps(base_reply, ensure_ascii=False)}
RECENT AI REPLIES (DO NOT REPEAT PHRASING): {json.dumps(recent_ai[-3:], ensure_ascii=False)}
{repeat_note}

RULES:
- Sound like a warm, friendly, polite human web designer chatting one-on-one.
- Directly acknowledge what the user just said (their business name, category, question, or greeting) in a positive way.
- Keep it concise and easy to read (1 to 3 short sentences, unless it's a structured confirmation summary).
- NEVER sound robotic, repetitive, or mention internal system rules.
- Return ONLY the final reply text (no JSON, no quotes)."""

            res = await ai.generate_text(
                prompt=prompt,
                system_prompt=(
                    "You are a warm, friendly, intelligent Website Builder assistant. "
                    "Respond naturally in the user's exact language style with zero robotic repetition."
                ),
                temperature=0.85 if (is_repeat or already_similar_to_recent) else 0.72,
                max_tokens=240,
            )
            candidate = (res.get("text", "") if isinstance(res, dict) else str(res)).strip().strip('"')
            if candidate and len(candidate) >= 8:
                # Double-check anti-repetition against the immediately previous AI turn
                if recent_ai and _similarity(candidate, recent_ai[-1]) >= 0.85:
                    return WebsiteChatAssistant._pick_non_duplicate_fallback(
                        step_key, lang, candidate, recent_ai, repeat_count + 1, collected
                    )
                return candidate
        except Exception as exc:
            _log.warning(f"WebsiteChatAssistant craft_reply fallback: {exc}")

        return WebsiteChatAssistant._pick_non_duplicate_fallback(
            step_key, lang, base_reply, recent_ai, repeat_count, collected
        )

    @staticmethod
    async def answer_conversational(
        *,
        session: Any,
        user_message: str,
        conv_kind: str,
        step: str,
        sub_step: str,
        lang: str = "en",
    ) -> str:
        """
        Handles greetings, questions, doubts, or thank-yous warmly at ANY onboarding or post-gen stage,
        giving fresh modified responses if repeated, and gently guiding back to the active step.
        """
        msgs = getattr(session, "messages", []) or []
        collected = getattr(session, "collected_data", {}) or {}
        ctx = WebsiteChatAssistant.get_conversation_context(msgs, user_message)
        recent_ai = ctx["recent_ai_replies"]
        repeat_count = ctx["repeat_count"]

        next_prompt_hint = {
            ("business_details", "category"): "politely invite them to share their business type/category (e.g. cafe, salon, boutique, clinic, gym) and what they offer",
            ("business_details", "products_services"): f"ask what specific products or services their {collected.get('Business Category', 'business')} offers",
            ("business_name", "category"): "ask for their business or shop name to put on the website",
            ("design_choice", "category"): "ask if they want to see 3 recommended design styles or build directly",
            ("template_selection", "category"): "ask them to pick one of the recommended design options",
            ("industry_details", "category"): "ask what makes their business special or key highlights to feature",
            ("logo_check", "category"): "ask if they want to upload a logo or let AI generate one",
            ("confirmation", "category"): "ask if they're ready to click Build Website or edit any details",
            ("generated", "category"): "let them know they can ask for any changes like colors, fonts, images, sections, or text",
        }.get((step, sub_step if step == "business_details" else "category"), "gently invite them to continue building their website")

        try:
            ai = AIProviderFactory.get_provider(preferred="openai", tier="fast")
            lang_desc = _LANG_LABELS.get(lang, "English")
            safe_ctx = {
                k: collected.get(k)
                for k in ["Business Category", "Business Name", "Products/Services", "Location"]
                if collected.get(k)
            }
            prompt = f"""The user sent a {conv_kind} message inside our DhandhaGrow AI Website Builder chat.

LANGUAGE: {lang_desc}
USER MESSAGE: {json.dumps(user_message, ensure_ascii=False)}
KNOWN BUSINESS DETAILS SO FAR: {json.dumps(safe_ctx, ensure_ascii=False)}
REPEAT COUNT FOR THIS QUERY: {repeat_count}
PREVIOUS AI MESSAGES (NEVER REPEAT SAME WORDING): {json.dumps(recent_ai[-4:], ensure_ascii=False)}

WHAT YOU CAN SHARE IF THEY ASKED ABOUT WEBSITE BUILDER:
- We build complete multi-page business websites (Home, About, Services/Products, Contact) with custom themes, dynamic AI logos, responsive mobile preview, and instant post-build edits (colors, fonts, sections, text, images).
- They can chat in English, Hindi, or Hinglish.

YOUR TASK:
1. Respond warmly and directly to their message ({conv_kind}).
2. If repeat_count >= 1, phrase your answer differently from previous turns and add a fresh helpful example or friendly suggestion!
3. Smoothly {next_prompt_hint}.
4. Keep it friendly, conversational, and concise (2-3 sentences max). Return ONLY the message text."""

            res = await ai.generate_text(
                prompt=prompt,
                system_prompt="You are a warm, helpful human-like AI Website Builder guide. Be friendly, clear, and never repetitive.",
                temperature=0.85,
                max_tokens=220,
            )
            text = (res.get("text", "") if isinstance(res, dict) else str(res)).strip().strip('"')
            if text and len(text) >= 8:
                return text
        except Exception as exc:
            _log.warning(f"WebsiteChatAssistant answer_conversational fallback: {exc}")

        fallback_key = (
            "pause_listen"
            if conv_kind == "pause_listen"
            else "initial_greeting"
            if conv_kind == "greeting"
            else "ask_category"
        )
        default_line = (
            _STEP_FALLBACK_VARIANTS[fallback_key].get(lang, _STEP_FALLBACK_VARIANTS[fallback_key]["en"])[0]
        )
        return WebsiteChatAssistant._pick_non_duplicate_fallback(
            fallback_key,
            lang,
            default_line,
            recent_ai,
            repeat_count,
            collected,
        )
