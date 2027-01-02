import asyncio
import json
import random
import re
import uuid
import logging
import urllib.parse
from datetime import datetime, timezone
from typing import Any, Optional, Tuple

from bson import ObjectId
from fastapi import HTTPException

from app.core.database import get_database
from app.models.website_builder import WebsiteProject, WebsiteBuilderSession
from app.services.business_service import BusinessService
from app.services.brand_service import get_brand_kit
from app.services.website_chat_assistant import (
    WebsiteChatAssistant,
    _STEP_FALLBACK_VARIANTS,
)
from app.services.website_design_system import (
    detect_site_language,
    get_language_pack,
    resolve_design_system,
)
from app.ai.factory import AIProviderFactory

logger = logging.getLogger(__name__)


class WebsiteBuilderService:

    # ---------------------------------------------------------
    # MULTI-LANGUAGE & LOCALIZATION ENGINE
    # ---------------------------------------------------------

    @staticmethod
    def detect_language_mode(text: str, current_lang: str = "en") -> str:
        """
        Detects user language preference across English, Hindi (Devanagari), Hinglish,
        and regional Indian languages (Marathi, Gujarati, Punjabi, Bengali, Tamil, Telugu, Kannada, Malayalam).
        """
        return detect_site_language(text, current_lang=current_lang)

    @staticmethod
    def get_localized_text(key: str, lang: str = "en", **kwargs) -> str:
        lang = lang or "en"
        MESSAGES = {
            "initial_greeting": {
                "en": "Hi! What type of business do you run, and what products or services do you offer?",
                "hinglish": "Namaste! Aap kis type ka business chalate hain aur kaun se products ya services offer karte hain?",
                "hi": "नमस्ते! आप किस प्रकार का व्यवसाय चलाते हैं और कौन से उत्पाद या सेवाएँ प्रदान करते हैं?"
            },
            "ask_category": {
                "en": "Please tell me what type of business you run. For example, a farm house, stationery shop, sweet shop, gym, clinic, or restaurant.",
                "hinglish": "Kripya batayein aap kis type ka business chalate hain? Jaise ki farm house, stationery shop, sweet shop, gym, clinic ya restaurant.",
                "hi": "कृपया बताएं कि आप किस प्रकार का व्यवसाय चलाते हैं? जैसे कि फार्म हाउस, स्टेशनरी शॉप, मिठाई की दुकान, जिम, क्लीनिक या रेस्टोरेंट।"
            },
            "got_category_ask_products": {
                "en": "Got it! You run a {category}. What products or services do you offer?",
                "hinglish": "Samajh gaya! Aapka {category} ka business hai. Aap kaun se products ya services offer karte hain?",
                "hi": "समझ गया! आपका {category} का व्यवसाय है। आप कौन से उत्पाद या सेवाएँ प्रदान करते हैं?"
            },
            "ask_name": {
                "en": "Great! What is the name of your business or shop?",
                "hinglish": "Bahut badiya! Aapki dukaan ya business ka kya naam hai?",
                "hi": "बहुत बढ़िया! आपकी दुकान या व्यवसाय का क्या नाम है?"
            },
            "ask_name_retry": {
                "en": "Please enter the name you want to display on your website.",
                "hinglish": "Kripya apni dukaan ya business ka naam batayein jo website par dikhana hai.",
                "hi": "कृपया वह नाम दर्ज करें जो आप अपनी वेबसाइट पर प्रदर्शित करना चाहते हैं।"
            },
            "nice_to_meet": {
                "en": "Nice to meet you, {name}! Would you like me to recommend three designs or build directly?",
                "hinglish": "Aapse milkar accha laga, {name}! Kya aap 3 design options dekhna chahenge ya direct website banayein?",
                "hi": "आपसे मिलकर खुशी हुई, {name}! क्या आप 3 डिज़ाइन विकल्प देखना चाहेंगे या सीधे वेबसाइट बनाएं?"
            },
            "templates_intro": {
                "en": "Here are three designs created for your {category}. Select one to continue.",
                "hinglish": "Yeh rahe aapke {category} ke liye 3 sundar designs. Aage badhne ke liye koi ek select karein ya batayein.",
                "hi": "ये रहे आपके {category} के लिए 3 बेहतरीन डिज़ाइन। आगे बढ़ने के लिए कोई एक चुनें।"
            },
            "ask_industry_default": {
                "en": "What makes your business special, or what are the key highlights you want customers to see on your website?",
                "hinglish": "Aapke business ki kya khaasiyat hai, ya website par aap kya mukhya highlights dikhana chahenge?",
                "hi": "आपके व्यवसाय की क्या खासियत है, या वेबसाइट पर आप मुख्य रूप से क्या दिखाना चाहेंगे?"
            },
            "ask_logo": {
                "en": "Do you have an existing logo for {name}, or would you like me to auto-generate a custom logo for you?",
                "hinglish": "Kya aapke paas {name} ka logo hai, ya hum aapke liye ek stylish AI logo generate kar dein?",
                "hi": "क्या आपके पास {name} का लोगो है, या हम आपके लिए एक नया आकर्षक लोगो बना दें?"
            },
            "summary": {
                "en": (
                    "Here is your website information:\n\n"
                    "• Business: {name}\n"
                    "• Category: {category}\n"
                    "• Offerings: {offerings}\n"
                    "• Design: {design}\n"
                    "• Logo: {logo_info}\n\n"
                    "Would you like me to build your website now?"
                ),
                "hinglish": (
                    "Aapki website ki details taiyar hain:\n\n"
                    "• Business: {name}\n"
                    "• Category: {category}\n"
                    "• Offerings: {offerings}\n"
                    "• Design: {design}\n"
                    "• Logo: {logo_info}\n\n"
                    "Kya hum abhi aapki website bana dein?"
                ),
                "hi": (
                    "आपकी वेबसाइट की जानकारी तैयार है:\n\n"
                    "• व्यवसाय: {name}\n"
                    "• श्रेणी: {category}\n"
                    "• उत्पाद/सेवाएँ: {offerings}\n"
                    "• डिज़ाइन: {design}\n"
                    "• लोगो: {logo_info}\n\n"
                    "क्या हम अभी आपकी वेबसाइट बनाएं?"
                )
            },
            "generating": {
                "en": "Creating your website. Preparing your layout, content, and images...",
                "hinglish": "Aapki website ban rahi hai. Layout, content aur images taiyar kiye ja rahe hain...",
                "hi": "आपकी वेबसाइट बनाई जा रही है। लेआउट, सामग्री और तस्वीरें तैयार की जा रही हैं..."
            },
            "generated_ready": {
                "en": "Your website for {name} has been generated! You can now preview and edit it.",
                "hinglish": "Aapki {name} ki website ban chuki hai! Ab aap ise preview aur edit kar sakte hain.",
                "hi": "आपकी {name} की वेबसाइट बन चुकी है! अब आप इसका पूर्वावलोकन और संपादन कर सकते हैं।"
            }
        }
        tmpl = MESSAGES.get(key, {}).get(lang) or MESSAGES.get(key, {}).get("en", "")
        return tmpl.format(**kwargs) if tmpl else ""

    # ---------------------------------------------------------
    # GREETING & INTENT HELPERS
    # ---------------------------------------------------------

    @staticmethod
    def is_greeting(text: str) -> bool:
        if not text:
            return False
        clean = text.lower().strip()
        clean_punct = re.sub(r"[^\w\s]", "", clean)
        collapsed = re.sub(r"(.)\1+", r"\1", clean_punct)
        reduced = re.sub(r"([a-z])\1{2,}", r"\1", clean_punct)
        reduced_two = re.sub(r"([a-z])\1{2,}", r"\1\1", clean_punct)
        greetings = {
            "hi", "hii", "hello", "helo", "hey", "hlo", "yo", "sup", "namaste", "pranam",
            "good morning", "good evening", "good afternoon", "halo", "kese ho", "kaise ho",
            "kya haal", "ram ram", "radhe radhe", "salaam", "adaab", "ola", "ciao", "hola"
        }
        return any(cand in greetings for cand in [clean, clean_punct, collapsed, reduced, reduced_two])

    # ---------------------------------------------------------
    # DYNAMIC LOGO GENERATOR
    # ---------------------------------------------------------

    @staticmethod
    def generate_dynamic_logo(business_name: str, category: str = "", primary_color: str = "#0284C7") -> str:
        clean_name = (business_name or "Business").strip()
        words = clean_name.split()
        initials = "".join([w[0].upper() for w in words[:2]]) if words else "B"
        color = primary_color if (primary_color and primary_color.startswith("#")) else "#0284C7"
        cat_lower = (category or "").lower()

        if any(w in cat_lower for w in ["medical", "clinic", "pharmacy", "chemist", "doctor", "hospital", "dawa", "dawai"]):
            icon_svg = (
                f'<circle cx="50" cy="50" r="46" fill="{color}" />'
                f'<circle cx="50" cy="50" r="41" fill="none" stroke="#ffffff" stroke-width="2.5" opacity="0.4" />'
                f'<path d="M42 26 H58 V42 H74 V58 H58 V74 H42 V58 H26 V42 H42 Z" fill="#ffffff" />'
                f'<circle cx="50" cy="50" r="6" fill="{color}" />'
            )
        elif any(w in cat_lower for w in ["gym", "fitness", "workout", "crossfit", "yoga"]):
            icon_svg = (
                f'<rect width="100" height="100" rx="24" fill="{color}" />'
                f'<rect x="20" y="44" width="60" height="12" rx="6" fill="#ffffff" />'
                f'<rect x="14" y="32" width="12" height="36" rx="5" fill="#ffffff" />'
                f'<rect x="74" y="32" width="12" height="36" rx="5" fill="#ffffff" />'
                f'<rect x="26" y="37" width="6" height="26" rx="3" fill="#ffffff" opacity="0.85" />'
                f'<rect x="68" y="37" width="6" height="26" rx="3" fill="#ffffff" opacity="0.85" />'
            )
        elif any(w in cat_lower for w in ["flower", "florist", "floral", "bloom"]):
            icon_svg = (
                f'<circle cx="50" cy="50" r="46" fill="{color}" />'
                f'<circle cx="50" cy="34" r="14" fill="#ffffff" opacity="0.9" />'
                f'<circle cx="66" cy="50" r="14" fill="#ffffff" opacity="0.9" />'
                f'<circle cx="50" cy="66" r="14" fill="#ffffff" opacity="0.9" />'
                f'<circle cx="34" cy="50" r="14" fill="#ffffff" opacity="0.9" />'
                f'<circle cx="50" cy="50" r="11" fill="#FBBF24" />'
            )
        elif any(w in cat_lower for w in ["sweet", "mithai", "bakery", "cafe", "korean sweet", "dessert"]):
            icon_svg = (
                f'<rect width="100" height="100" rx="24" fill="{color}" />'
                f'<path d="M30 40 Q50 20 70 40 Q80 60 70 75 Q50 85 30 75 Q20 60 30 40 Z" fill="#ffffff" opacity="0.95" />'
                f'<circle cx="50" cy="30" r="6" fill="#EF4444" />'
                f'<text x="50" y="66" font-family="Arial, sans-serif" font-size="18" font-weight="bold" fill="{color}" text-anchor="middle">{initials}</text>'
            )
        elif any(w in cat_lower for w in ["stationery", "book", "scholar", "pen"]):
            icon_svg = (
                f'<rect width="100" height="100" rx="24" fill="{color}" />'
                f'<path d="M22 32 Q50 26 50 72 Q50 26 78 32 V74 Q50 68 50 74 Q50 68 22 74 Z" fill="#ffffff" />'
                f'<line x1="50" y1="30" x2="50" y2="72" stroke="{color}" stroke-width="3" />'
            )
        elif any(w in cat_lower for w in ["server", "cloud", "host", "hosting", "data center", "datacenter", "vps"]):
            icon_svg = (
                f'<rect width="100" height="100" rx="24" fill="{color}" />'
                f'<rect x="22" y="24" width="56" height="14" rx="4" fill="#ffffff" />'
                f'<circle cx="30" cy="31" r="2.5" fill="{color}" />'
                f'<circle cx="38" cy="31" r="2.5" fill="{color}" />'
                f'<rect x="22" y="43" width="56" height="14" rx="4" fill="#ffffff" />'
                f'<circle cx="30" cy="50" r="2.5" fill="{color}" />'
                f'<circle cx="38" cy="50" r="2.5" fill="{color}" />'
                f'<rect x="22" y="62" width="56" height="14" rx="4" fill="#ffffff" />'
                f'<circle cx="30" cy="69" r="2.5" fill="{color}" />'
                f'<circle cx="38" cy="69" r="2.5" fill="{color}" />'
            )
        elif any(w in cat_lower for w in ["farm", "resort", "nature", "villa"]):
            icon_svg = (
                f'<rect width="100" height="100" rx="24" fill="{color}" />'
                f'<circle cx="70" cy="30" r="12" fill="#FBBF24" />'
                f'<path d="M30 75 L50 35 L70 75 Z" fill="#ffffff" opacity="0.9" />'
                f'<rect x="47" y="65" width="6" height="15" fill="#ffffff" />'
            )
        else:
            icon_svg = (
                f'<rect width="100" height="100" rx="24" fill="{color}" />'
                f'<rect x="8" y="8" width="84" height="84" rx="18" fill="none" stroke="#ffffff" stroke-width="3" opacity="0.35" />'
                f'<text x="50" y="63" font-family="Arial, sans-serif" font-size="34" font-weight="bold" fill="#ffffff" text-anchor="middle">{initials}</text>'
            )

        svg_data = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100" width="100" height="100">{icon_svg}</svg>'
        encoded_svg = urllib.parse.quote(svg_data)
        return f"data:image/svg+xml;utf8,{encoded_svg}"

    # ---------------------------------------------------------
    # BUSINESS CATEGORY DETECTION & EXTRACTION
    # ---------------------------------------------------------

    CATEGORY_KEYWORDS = {
        "Servers & Cloud Hosting": [
            "सर्वर", "क्लाउड", "होस्टिंग", "डेटा सेंटर", "servers", "server", "cloud servers", "dedicated servers",
            "cloud hosting", "web hosting", "vps", "data center", "datacenter", "bare metal", "hosting services",
            "server hosting", "linux servers", "windows servers", "cloud storage", "domain hosting"
        ],
        "Farm House & Resort": [
            "फार्म हाउस", "फार्महाउस", "रिसॉर्ट", "farm house", "farmhouse", "farm stay", "resort", "agro tourism",
            "dairy farm", "poultry farm", "agriculture", "homestay", "villa", "cottage"
        ],
        "Stationery & Books": [
            "स्टेशनरी", "किताब", "किताबें", "बुक्स", "stationery", "stationery shop", "stationery store", "books",
            "book shop", "bookstore", "office supplies", "photocopy", "printing",
            "gift shop", "novelty shop", "paper craft", "notebook", "pens", "pencils", "art supplies"
        ],
        "Korean Sweet Shop": [
            "कोरियन", "कोरियन मिठाई", "korean sweet", "korean sweets", "korean sweet shop", "bingsu",
            "mochi", "korean bakery", "korean cafe", "asian dessert", "taiyaki",
            "k-sweet", "korean dessert"
        ],
        "Indian Sweet Shop": [
            "मिठाई", "स्वीट शॉप", "हलवाई", "लड्डू", "बर्फी", "indian sweet shop", "sweet shop", "indian sweet", "mithai", "mithai shop",
            "sweets", "ladoo", "laddu", "barfi", "jalebi",
            "gulab jamun", "rasgulla", "kaju katli"
        ],
        "Flower Shop": [
            "फूल", "फूलों", "बुके", "flower shop", "florist", "flowers", "bouquets",
            "roses", "tulips", "floral arrangements", "flower stall"
        ],
        "Gym & Fitness": [
            "जिम", "फिटनेस", "व्यायाम", "gym", "fitness center", "fitness centre",
            "workout", "personal training", "fitness studio", "yoga", "pilates",
            "crossfit", "bodybuilding"
        ],
        "Restaurant & Cafe": [
            "रेस्टोरेंट", "होटल", "ढाबा", "कैफे", "बेकरी", "restaurant", "cafe", "food shop", "eatery",
            "diner", "bakery", "pizza", "burger", "dhaba", "fast food", "bistro", "coffee shop"
        ],
        "Clothing & Fashion": [
            "कपड़े", "साड़ी", "गारमेंट्स", "बुटीक", "clothing store", "fashion store", "boutique",
            "clothes", "apparel", "garments", "saree", "lehenga", "tailor", "menswear", "womenswear"
        ],
        "Beauty Salon & Spa": [
            "सैलून", "पार्लर", "ब्यूटी पार्लर", "स्पा", "salon", "beauty parlour", "beauty parlor",
            "hair salon", "spa", "makeup studio", "barber shop", "nail salon"
        ],
        "Jewellery Store": [
            "ज्वेलरी", "गहने", "सोने", "चांदी", "jewellery", "jewelry", "gold shop", "diamond store", "silver shop", "jeweller"
        ],
        "Grocery & Kirana": [
            "किराना", "राशन", "जनरल स्टोर", "grocery", "kirana", "supermarket", "general store", "provisions", "mart", "departmental store"
        ],
        "Medical & Clinic": [
            "मेडिकल", "दवा", "दवाई", "दवाइयों", "औषधि", "क्लीनिक", "डॉक्टर", "अस्पताल", "फार्मेसी", "इलाज",
            "medical", "medicals", "medical shop", "medical store", "pharmacy", "chemist", "chemist shop",
            "clinic", "dental clinic", "doctor", "hospital", "physiotherapy", "pathology", "diagnostic center",
            "treatment", "medicine", "medicines", "healthcare"
        ],
        "Automotive & Garage": [
            "गैराज", "मैकेनिक", "सर्विसिंग", "car repair", "garage", "mechanic", "auto repair", "bike repair", "car wash", "tyres", "auto garage"
        ],
        "Education & Coaching": [
            "कोचिंग", "ट्यूशन", "स्कूल", "एकेडमी", "coaching", "tuition", "classes", "institute", "school", "academy", "training institute"
        ],
        "Real Estate": [
            "प्रॉपर्टी", "रियल एस्टेट", "बिल्डर", "real estate", "property dealer", "property business", "realty", "construction", "builder"
        ],
        "Technology Business": [
            "सॉफ्टवेयर", "आईटी", "software company", "it company", "technology company",
            "web development", "digital agency", "software agency", "tech startup"
        ],
        "Photography & Studio": [
            "फोटोग्राफी", "स्टूडियो", "photography", "photo studio", "videography", "photographer", "camera studio"
        ],
        "Handicrafts & Gifts": [
            "हस्तशिल्प", "गिफ्ट", "handicrafts", "gift store", "handmade items", "pottery", "art store"
        ]
    }

    @staticmethod
    def detect_business_category(message: str) -> Optional[str]:
        text = message.lower().strip()
        if not text:
            return None

        if WebsiteBuilderService.is_greeting(text):
            return None

        scored_matches = []
        for category, keywords in WebsiteBuilderService.CATEGORY_KEYWORDS.items():
            for kw in keywords:
                if re.search(r"(?<!\w)" + re.escape(kw) + r"(?!\w)", text):
                    scored_matches.append((len(kw), category))

        if scored_matches:
            scored_matches.sort(key=lambda x: x[0], reverse=True)
            return scored_matches[0][1]

        patterns = [
            r"(?:i have|i run|i ran|we have|we run|owner of|managing|dealing in|start|starting|make|making|create|creating)\s+(?:an?|the|my)?\s*(?:website for\s+)?(?:business of|shop of|store of|work of|service of)?\s*([a-zA-Z\u0900-\u097F\s]{2,35}?)(?=\s+(?:called|named|for|with|selling|offering|which|that|and|in|at|shop|store|business|center|centre|clinic|services|solutions)\b|[,.\n]|$)",
            r"(?:mera|meri|humara|humari|मेरी|मेरा|हमारा|हमारी)\s+(?:ek\s+|एक\s+)?([a-zA-Z\u0900-\u097F\s]{2,35}?)(?=\s+(?:hai|he|ka business|ki dukaan|dukaan|ke liye|की दुकान|का बिजनेस|है)\b|[,.\n]|$)",
            r"(?:website for|website chahiye|वेबसाइट चाहिए)\s+(?:an?|my|meri|ek|एक|मेरी)?\s*([a-zA-Z\u0900-\u097F\s]{2,35}?)(?=\s+(?:called|named|ke liye|selling|offering|with|and|in|at)\b|[,.\n]|$)",
        ]

        stopwords = {
            "hi", "hii", "hello", "hey", "yes", "no", "ok", "okay", "thanks", "website",
            "build", "build website", "build the website", "told you already",
            "already told", "help me", "please", "kripya", "generate", "shuru",
            "build directly", "direct", "direct website", "recommend", "recommend designs",
            "नमस्ते", "हाँ", "नहीं", "वेबसाइट"
        }

        if text in stopwords or WebsiteBuilderService.is_greeting(text):
            return None

        for pat in patterns:
            match = re.search(pat, text, re.IGNORECASE)
            if match:
                candidate = match.group(1).strip(" .")
                cand_lower = candidate.lower()
                if cand_lower not in stopwords and not WebsiteBuilderService.is_greeting(cand_lower) and len(cand_lower) >= 2 and len(cand_lower) <= 35:
                    cleaned = re.sub(
                        r"^(a|an|the|my|meri|mera|humara|humari|our|ek|एक|मेरी|मेरा|हमारे|हमारी)\s+",
                        "",
                        cand_lower
                    ).strip()
                    cleaned = re.sub(
                        r"^(business of|shop of|store of|work of|service of|services of|trading of|dealing in|company of|agency of)\s+",
                        "",
                        cleaned
                    ).strip()
                    cleaned = re.sub(
                        r"\s+(ka business|ki dukaan|dukaan|shop|store|center|centre|services|ke liye|का बिजनेस|की दुकान|दुकान)$",
                        "",
                        cleaned
                    ).strip()
                    if cleaned and cleaned not in stopwords and not WebsiteBuilderService.is_greeting(cleaned):
                        for category, keywords in WebsiteBuilderService.CATEGORY_KEYWORDS.items():
                            for kw in keywords:
                                if kw == cleaned or re.search(r"(?<!\w)" + re.escape(kw) + r"(?!\w)", cleaned):
                                    return category
                        return cleaned.title()

        return None

    @staticmethod
    def _clean_extracted_name(raw: Optional[str]) -> Optional[str]:
        if not raw:
            return None
        cleaned = str(raw).strip(" .'\"-:,")
        cleaned = re.sub(r"\s+(hai|he)$", "", cleaned, flags=re.IGNORECASE).strip(" .'\"-:,")
        stopwords_name = {
            "i need", "i want", "website", "shop", "business", "store",
            "no", "yes", "ok", "okay", "banao", "chahiye", "null", "none",
        }
        if not cleaned or len(cleaned) < 2 or len(cleaned) > 80 or len(cleaned.split()) > 8:
            return None
        if cleaned.lower() in stopwords_name or WebsiteBuilderService.is_greeting(cleaned):
            return None
        return cleaned

    @staticmethod
    def _get_design_options(lang: str) -> list:
        if lang == "hinglish":
            return [
                {"label": "✨ Recommend Designs", "action": "recommend"},
                {"label": "⚡ Direct Website Banao", "action": "build_directly"},
            ]
        if lang == "hi":
            return [
                {"label": "✨ डिज़ाइन सुझाव देखें", "action": "recommend"},
                {"label": "⚡ सीधे वेबसाइट बनाएं", "action": "build_directly"},
            ]
        return [
            {"label": "✨ Recommend Designs", "action": "recommend"},
            {"label": "⚡ Build Directly", "action": "build_directly"},
        ]

    @staticmethod
    def extract_business_details(message: str, existing: dict) -> dict:
        result = {}
        msg_lower = (message or "").lower().strip()
        if not msg_lower:
            return result

        is_correction = bool(
            re.search(
                r"\b(?:no|not|nahi|nhi|actually|wrong|galat|badal do|instead|nahi balki|i meant)\b",
                msg_lower,
            )
            or any(
                msg_lower.startswith(p)
                for p in ["i run a", "i have a", "we run a", "we have a", "meri dukaan", "mera business", "humara business"]
            )
        )

        category = WebsiteBuilderService.detect_business_category(message)
        existing_cat = existing.get("Business Category")
        is_bad_existing = existing_cat in ["Hii", "Hi", "Hello", "Hey", "Hlo", "None", "", None]

        if category and (is_correction or not existing_cat or is_bad_existing):
            result["Business Category"] = category

        text = message.strip()

        # Clause-bounded Products / Services patterns (never swallow business name/location/contact)
        prod_stop = r"(?=\s*(?:[.\n!?]|(?:my business|business name|shop name|store name|brand name|dukaan ka naam|called|named|located|phone|contact|email|website)\b|(?:located\s+in|in|from|at)\s+[A-Z]|$))"
        patterns = [
            rf"(?:i sell|we sell|selling|products are|we offer|i offer|offering|services include|we provide|i provide|specializing in|specialize in|dealing in|hum bechte hain|hamare paas)\s+([^.\n!?]+?){prod_stop}",
            rf"(?:everything related to|everything related)\s+([^.\n!?]+?){prod_stop}",
            r"(?:hum|ham|we|yahan|yaha|yahaan|hamare yahan)\s+([a-zA-Z0-9\u0900-\u097F,\s&/\-]{2,70}?)\s+(?:bechte hain|bechta hoon|milta hai|milti hai|banate hain|dete hain|services dete hain)\b",
            rf"(?:with)\s+([a-zA-Z0-9\u0900-\u097F,\s&/\-]{{3,80}}?){prod_stop}",
        ]

        for pattern in patterns:
            match = re.search(pattern, text, re.IGNORECASE)
            if match:
                prod_val = re.sub(r"^(?:aur|and|hum|we)\s+", "", match.group(1).strip(" .,"), flags=re.IGNORECASE).strip(" .,")
                if prod_val and len(prod_val) >= 2:
                    result["Products/Services"] = prod_val[:200]
                    break

        name_stop = r"(?=\s+(?:hai|he|and|aur|which|that|selling|offering|we|i|hum|in|at|from|with|for|located)\b|[,.\n!?]|$)"
        name_patterns = [
            rf"(?:my business name is|business name is|shop name is|store name is|brand name is|brand is|dukaan ka naam hai|dukaan ka naam|business ka naam|naam hai)\s+([a-zA-Z0-9\u0900-\u097F&'._\-\s]{{2,60}}?){name_stop}",
            rf"(?:my shop is called|my store is called|my business is called|called|named)\s+([a-zA-Z0-9\u0900-\u097F&'._\-\s]{{2,60}}?){name_stop}",
            r"(?:website\s+for|for)\s+(?:my\s+(?:shop|store|business|company|brand)\s+)?([A-Z][a-zA-Z0-9&'._\-]{1,35}(?:\s+[A-Z][a-zA-Z0-9&'._\-]{1,25})?)(?=\s+(?:located|in|at|from|with|selling|offering|and)\b|[,.\n!?]|$)",
            rf"([a-zA-Z0-9\u0900-\u097F&'._\-\s]{{2,50}}?)\s+(?:ke naam se|naam se)\b",
        ]

        for pattern in name_patterns:
            match = re.search(pattern, text, re.IGNORECASE if "website\\s+for" not in pattern else 0)
            if match:
                cleaned_name = WebsiteBuilderService._clean_extracted_name(match.group(1))
                if cleaned_name:
                    result["Business Name"] = cleaned_name
                    break

        # Extract Location, Phone, Email if explicitly given
        loc_match = re.search(
            r"(?:located in|based in|from|city is|in)\s+([A-Z][a-zA-Z\s]{1,30}?)(?=\s+(?:with|selling|offering|and|for|phone|email)\b|[,.\n!?]|$)",
            text,
        )
        if loc_match:
            loc_cand = loc_match.group(1).strip(" .,")
            if loc_cand and loc_cand.lower() not in {"india", "english", "hindi", "hinglish"} and len(loc_cand.split()) <= 3:
                result["Location"] = loc_cand

        email_match = re.search(r"([a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,})", text)
        if email_match:
            result["Email"] = email_match.group(1).strip()

        phone_match = re.search(r"(?:\+?91[\s\-]?)?([6-9]\d{9})\b", text)
        if phone_match:
            result["Phone"] = phone_match.group(0).strip()

        if is_correction:
            result["_is_correction"] = True

        return result

    @staticmethod
    async def extract_business_details_smart(
        message: str,
        existing: dict,
        onboarding_step: str = "business_details",
    ) -> dict:
        """
        Hybrid entity extractor:
        1. Runs clean bounded regex extraction immediately.
        2. For multi-word descriptive queries (>2 words, non-greeting), calls AI JSON extraction
           so English/Hindi/Hinglish full-sentence queries extract only crisp structured fields
           instead of swallowing the entire prompt.
        3. Falls back safely to regex extraction on any AI/network failure.
        """
        regex_extracted = WebsiteBuilderService.extract_business_details(message, existing)

        text = (message or "").strip()
        if not text or WebsiteBuilderService.is_greeting(text) or len(text.split()) <= 2:
            return regex_extracted

        try:
            ai = AIProviderFactory.get_provider(preferred="openai")
            known_context = {
                k: existing.get(k)
                for k in ["Business Category", "Business Name", "Products/Services", "Location"]
                if existing and existing.get(k)
            }
            known_categories = list(WebsiteBuilderService.CATEGORY_KEYWORDS.keys())
            prompt = f"""
Extract ONLY explicitly mentioned business details from the user's message.
Strict rules:
- NEVER copy the full user sentence into business_name or business_category.
- Return null for any field NOT explicitly stated in the user's message.
- Map business_category to one of these canonical categories when clearly matching, or a short 1-3 word category name otherwise: {json.dumps(known_categories)}.
- Extract business_name strictly as the brand/shop name (e.g., "Sweet Crust", "FitZone").
- Extract products_services strictly as concise comma-separated items/services (e.g., "cakes, pastries, custom birthday cakes").

Current onboarding step: {onboarding_step}
Already collected context: {json.dumps(known_context, ensure_ascii=False)}
User message: {json.dumps(text, ensure_ascii=False)}

Return ONLY valid JSON:
{{
  "business_category": string | null,
  "business_name": string | null,
  "products_services": string | null,
  "location": string | null,
  "phone": string | null,
  "email": string | null,
  "tagline": string | null,
  "is_correction": boolean,
  "wants_fast_build": boolean
}}
"""
            ai_res = await ai.generate_json(
                prompt,
                system_prompt=(
                    "You are a strict entity extractor for English, Hindi, and Hinglish business queries. "
                    "Extract crisp individual fields only; never dump full sentences into fields."
                ),
                temperature=0.0,
                max_tokens=320,
            )
            if isinstance(ai_res, dict):
                merged = dict(regex_extracted)
                existing_cat = (existing or {}).get("Business Category")
                is_bad_existing = existing_cat in ["Hii", "Hi", "Hello", "Hey", "Hlo", "None", "", None]
                ai_correction = bool(ai_res.get("is_correction")) or bool(regex_extracted.get("_is_correction"))

                raw_cat = ai_res.get("business_category")
                if isinstance(raw_cat, str) and raw_cat.strip() and len(raw_cat.strip()) <= 50:
                    norm_cat = WebsiteBuilderService.detect_business_category(raw_cat) or raw_cat.strip()
                    if norm_cat and (ai_correction or not existing_cat or is_bad_existing):
                        merged["Business Category"] = norm_cat

                raw_name = ai_res.get("business_name")
                cleaned_ai_name = WebsiteBuilderService._clean_extracted_name(raw_name if isinstance(raw_name, str) else None)
                if cleaned_ai_name:
                    merged["Business Name"] = cleaned_ai_name

                raw_prod = ai_res.get("products_services")
                if isinstance(raw_prod, str) and raw_prod.strip() and len(raw_prod.strip()) <= 220:
                    merged["Products/Services"] = raw_prod.strip(" .")
                elif isinstance(raw_prod, list):
                    joined = ", ".join(str(x).strip() for x in raw_prod if str(x).strip())
                    if joined:
                        merged["Products/Services"] = joined[:220]

                for src_key, dst_key, max_len in [
                    ("location", "Location", 80),
                    ("phone", "Phone", 25),
                    ("email", "Email", 100),
                    ("tagline", "Tagline", 120),
                ]:
                    val = ai_res.get(src_key)
                    if isinstance(val, str) and val.strip() and len(val.strip()) <= max_len:
                        merged[dst_key] = val.strip()

                if ai_res.get("wants_fast_build"):
                    merged["wants_fast_build"] = True
                if ai_correction:
                    merged["_is_correction"] = True
                return merged
        except Exception as exc:
            logger.warning("Smart extractor falling back to regex: %s", exc)

        return regex_extracted

    @staticmethod
    def normalize_text(value: Any) -> str:
        if value is None:
            return ""
        return str(value).strip()

    # ---------------------------------------------------------
    # IMAGE RESOLUTION
    # ---------------------------------------------------------

    @staticmethod
    def resolve_curated_image(
        category: str = "",
        prompt: str = "",
        index: int = 0,
        is_hero: bool = False
    ) -> str:

        text = f"{category} {prompt}".lower()

        galleries = {
            "Servers & Cloud Hosting": [
                "https://images.unsplash.com/photo-1558494949-ef010cbdcc31?auto=format&fit=crop&w=1200&q=85",
                "https://images.unsplash.com/photo-1544197150-b99a580bb7a8?auto=format&fit=crop&w=900&q=85",
                "https://images.unsplash.com/photo-1562774053-701939374585?auto=format&fit=crop&w=900&q=85",
                "https://images.unsplash.com/photo-1587560699334-cc4ff634909a?auto=format&fit=crop&w=900&q=85",
                "https://images.unsplash.com/photo-1520869562399-e772f042f422?auto=format&fit=crop&w=900&q=85",
            ],
            "Farm House & Resort": [
                "https://images.unsplash.com/photo-1500076656116-558758c991c1?auto=format&fit=crop&w=1200&q=85",
                "https://images.unsplash.com/photo-1500382017468-9049fed747ef?auto=format&fit=crop&w=900&q=85",
                "https://images.unsplash.com/photo-1544816155-12df9643f363?auto=format&fit=crop&w=900&q=85",
                "https://images.unsplash.com/photo-1464226184884-fa280b87c399?auto=format&fit=crop&w=900&q=85",
            ],
            "Stationery & Books": [
                "https://images.unsplash.com/photo-1583485088034-697b5bc54ccd?auto=format&fit=crop&w=1200&q=85",
                "https://images.unsplash.com/photo-1516962215378-7fa2e137ae93?auto=format&fit=crop&w=900&q=85",
                "https://images.unsplash.com/photo-1456735190827-d1262f71b8a3?auto=format&fit=crop&w=900&q=85",
                "https://images.unsplash.com/photo-1507842229456-0640f3531dbb?auto=format&fit=crop&w=900&q=85",
            ],
            "Korean Sweet Shop": [
                "https://images.unsplash.com/photo-1509440159596-0249088772ff?auto=format&fit=crop&w=1200&q=85",
                "https://images.unsplash.com/photo-1579372786545-d24232daf58c?auto=format&fit=crop&w=900&q=85",
                "https://images.unsplash.com/photo-1587314168485-3236d6710814?auto=format&fit=crop&w=900&q=85",
                "https://images.unsplash.com/photo-1551024709-8f23befc6f87?auto=format&fit=crop&w=900&q=85",
            ],
            "Grocery & Kirana": [
                "https://images.unsplash.com/photo-1542838132-92c53300491e?auto=format&fit=crop&w=1200&q=85",
                "https://images.unsplash.com/photo-1578916171728-46686eac8d58?auto=format&fit=crop&w=900&q=85",
                "https://images.unsplash.com/photo-1534723452862-4c874018d66d?auto=format&fit=crop&w=900&q=85",
            ],
            "Medical & Clinic": [
                "https://images.unsplash.com/photo-1519494026892-80bbd2d6fd0d?auto=format&fit=crop&w=1200&q=85",
                "https://images.unsplash.com/photo-1629909613654-28e377c37b09?auto=format&fit=crop&w=900&q=85",
                "https://images.unsplash.com/photo-1584515979956-d9f6e5d09982?auto=format&fit=crop&w=900&q=85",
            ],
            "Automotive & Garage": [
                "https://images.unsplash.com/photo-1486006920555-c77dce18193b?auto=format&fit=crop&w=1200&q=85",
                "https://images.unsplash.com/photo-1517524008697-84bbe3c3fd98?auto=format&fit=crop&w=900&q=85",
            ],
            "Education & Coaching": [
                "https://images.unsplash.com/photo-1523240795612-9a054b0db644?auto=format&fit=crop&w=1200&q=85",
                "https://images.unsplash.com/photo-1509062522246-3755977927d7?auto=format&fit=crop&w=900&q=85",
            ],
            "Indian Sweet Shop": [
                "https://images.unsplash.com/photo-1605197161470-5d4cc2c4c9d7?auto=format&fit=crop&w=1200&q=85",
                "https://images.unsplash.com/photo-1601050690597-df0568f70950?auto=format&fit=crop&w=900&q=85",
                "https://images.unsplash.com/photo-1576618148400-f54bed99fcfd?auto=format&fit=crop&w=900&q=85",
                "https://images.unsplash.com/photo-1606491956689-2ea866880c84?auto=format&fit=crop&w=900&q=85",
            ],
            "Flower Shop": [
                "https://images.unsplash.com/photo-1490750967868-88aa4486c946?auto=format&fit=crop&w=1200&q=85",
                "https://images.unsplash.com/photo-1520763185298-1b434c919102?auto=format&fit=crop&w=900&q=85",
                "https://images.unsplash.com/photo-1494972308805-463bc619d34e?auto=format&fit=crop&w=900&q=85",
                "https://images.unsplash.com/photo-1525310072745-f49212b5ac6d?auto=format&fit=crop&w=900&q=85",
                "https://images.unsplash.com/photo-1561181286-d3fee7d55364?auto=format&fit=crop&w=900&q=85",
                "https://images.unsplash.com/photo-1508610048659-a06b669e3321?auto=format&fit=crop&w=900&q=85",
            ],
            "Gym & Fitness": [
                "https://images.unsplash.com/photo-1534438327276-14e5300c3a48?auto=format&fit=crop&w=1200&q=85",
                "https://images.unsplash.com/photo-1517836357463-d25dfeac3438?auto=format&fit=crop&w=900&q=85",
                "https://images.unsplash.com/photo-1534258936925-c58bed479fcb?auto=format&fit=crop&w=900&q=85",
                "https://images.unsplash.com/photo-1518611012118-696072aa579a?auto=format&fit=crop&w=900&q=85",
                "https://images.unsplash.com/photo-1571019613454-1cb2f99b2d8b?auto=format&fit=crop&w=900&q=85",
                "https://images.unsplash.com/photo-1583454110551-21f2fa2afe61?auto=format&fit=crop&w=900&q=85",
            ],
            "Restaurant": [
                "https://images.unsplash.com/photo-1517248135467-4c7edcad34c4?auto=format&fit=crop&w=1200&q=85",
                "https://images.unsplash.com/photo-1504674900247-0877df9cc836?auto=format&fit=crop&w=900&q=85",
                "https://images.unsplash.com/photo-1555396273-367ea4eb4db5?auto=format&fit=crop&w=900&q=85",
                "https://images.unsplash.com/photo-1565299624946-b28f40a0ae38?auto=format&fit=crop&w=900&q=85",
            ],
            "Clothing Store": [
                "https://images.unsplash.com/photo-1441986300917-64674bd600d8?auto=format&fit=crop&w=1200&q=85",
                "https://images.unsplash.com/photo-1490481651871-ab68de25d43d?auto=format&fit=crop&w=900&q=85",
                "https://images.unsplash.com/photo-1445205170230-053b83016050?auto=format&fit=crop&w=900&q=85",
                "https://images.unsplash.com/photo-1489987707025-afc232f7ea0f?auto=format&fit=crop&w=900&q=85",
            ],
            "Beauty Salon": [
                "https://images.unsplash.com/photo-1560066984-138dadb4c035?auto=format&fit=crop&w=1200&q=85",
                "https://images.unsplash.com/photo-1522337360788-8b13dee7a37e?auto=format&fit=crop&w=900&q=85",
                "https://images.unsplash.com/photo-1527799820374-dcf8d9d4a388?auto=format&fit=crop&w=900&q=85",
                "https://images.unsplash.com/photo-1516975080664-ed2fc6a32937?auto=format&fit=crop&w=900&q=85",
            ],
            "Jewellery Store": [
                "https://images.unsplash.com/photo-1515562141207-7a88fb7ce338?auto=format&fit=crop&w=1200&q=85",
                "https://images.unsplash.com/photo-1535632066927-ab7c9ab60908?auto=format&fit=crop&w=900&q=85",
                "https://images.unsplash.com/photo-1599643478518-a784e5dc4c8f?auto=format&fit=crop&w=900&q=85",
            ],
            "Real Estate": [
                "https://images.unsplash.com/photo-1600585154340-be6161a56a0c?auto=format&fit=crop&w=1200&q=85",
                "https://images.unsplash.com/photo-1600596542815-ffad4c1539a9?auto=format&fit=crop&w=900&q=85",
                "https://images.unsplash.com/photo-1512917774080-9991f1c4c750?auto=format&fit=crop&w=900&q=85",
            ],
            "Technology Business": [
                "https://images.unsplash.com/photo-1522071820081-009f0129c71c?auto=format&fit=crop&w=1200&q=85",
                "https://images.unsplash.com/photo-1460925895917-afdab827c52f?auto=format&fit=crop&w=900&q=85",
                "https://images.unsplash.com/photo-1531403009284-440f080d1e12?auto=format&fit=crop&w=900&q=85",
            ],
        }

        category_name = None
        for key in galleries:
            if key.lower() in text or any(word in text for word in key.lower().split() if len(word) > 2):
                category_name = key
                break

        if category_name:
            images = galleries[category_name]
            return images[index % len(images)]

        return (
            "https://images.unsplash.com/photo-1497366216548-37526070297c"
            "?auto=format&fit=crop&w=1200&q=80"
        )

    # ---------------------------------------------------------
    # BRAND COLORS
    # ---------------------------------------------------------

    @staticmethod
    @staticmethod
    def resolve_palette(
        text: str = "",
        category: str = "",
        brand_guidelines: dict = None,
        template_id: Optional[str] = None,
        template_name: Optional[str] = None,
        custom_prompt: Optional[str] = None,
    ) -> dict:
        return resolve_design_system(
            text=text,
            category=category,
            brand_guidelines=brand_guidelines,
            template_id=template_id,
            template_name=template_name,
            custom_prompt=custom_prompt,
        )

    # ---------------------------------------------------------
    # RICH HOMEPAGE SECTION GENERATORS
    # ---------------------------------------------------------

    @staticmethod
    def get_default_stats_section(category: str = "") -> dict:
        cat_lower = (category or "").lower()
        if any(w in cat_lower for w in ["server", "cloud", "host", "datacenter"]):
            items = [
                {"label": "Uptime Guarantee", "value": "99.99%", "description": "Enterprise grade reliability"},
                {"label": "Active Deployments", "value": "5,000+", "description": "High-performance servers"},
                {"label": "Network Speed", "value": "10 Gbps", "description": "Ultra-low latency connectivity"},
                {"label": "Support Availability", "value": "24/7/365", "description": "Dedicated technical team"}
            ]
        elif any(w in cat_lower for w in ["flower", "florist", "bouquet", "bloom"]):
            items = [
                {"label": "Fresh Daily Blooms", "value": "100%", "description": "Handpicked fresh morning blossoms"},
                {"label": "Arrangements Delivered", "value": "15,000+", "description": "Crafted with love & elegance"},
                {"label": "Express Delivery", "value": "Same-Day", "description": "Guaranteed on-time arrival"},
                {"label": "Customer Satisfaction", "value": "4.9 ★", "description": "Top-rated florist in town"}
            ]
        elif any(w in cat_lower for w in ["sweet", "mithai", "bakery", "cake", "confectionery"]):
            items = [
                {"label": "Pure Ingredients", "value": "100%", "description": "Authentic preparation & pure ghee"},
                {"label": "Signature Varieties", "value": "60+", "description": "Traditional & contemporary delicacies"},
                {"label": "Happy Foodies", "value": "25,000+", "description": "Celebrations made sweeter"},
                {"label": "Daily Preparation", "value": "Fresh Batch", "description": "Crafted daily without preservatives"}
            ]
        elif any(w in cat_lower for w in ["medical", "clinic", "pharma", "doctor", "health"]):
            items = [
                {"label": "Certified Medicines", "value": "100%", "description": "Genuine & verified healthcare products"},
                {"label": "Trusted Experience", "value": "15+ Years", "description": "Dedicated patient wellness"},
                {"label": "Support & Consultation", "value": "24/7", "description": "Always ready to assist you"},
                {"label": "Families Served", "value": "20,000+", "description": "Your neighborhood health partner"}
            ]
        elif any(w in cat_lower for w in ["farm", "resort", "hotel", "villa"]):
            items = [
                {"label": "Private Estate", "value": "10+ Acres", "description": "Lush green natural sanctuary"},
                {"label": "Successful Events", "value": "650+", "description": "Weddings, parties & retreats"},
                {"label": "Hospitality Rating", "value": "5 ★", "description": "Premium luxury & tranquility"},
                {"label": "Private Bookings", "value": "100%", "description": "Exclusive access & complete privacy"}
            ]
        elif any(w in cat_lower for w in ["stationery", "book", "office", "paper"]):
            items = [
                {"label": "Quality Supplies", "value": "10,000+", "description": "School, art & office essentials"},
                {"label": "Genuine Brands", "value": "100%", "description": "Authentic tools for creators & learners"},
                {"label": "Institutions Supplied", "value": "200+", "description": "Reliable bulk procurement"},
                {"label": "Customer Rating", "value": "4.9 ★", "description": "Top rated community stationer"}
            ]
        else:
            items = [
                {"label": "Quality Guarantee", "value": "100%", "description": "Uncompromised standards in every detail"},
                {"label": "Satisfied Clients", "value": "10,000+", "description": "Delivering happiness consistently"},
                {"label": "Speed of Service", "value": "Prompt", "description": "Reliable & fast response times"},
                {"label": "Verified Rating", "value": "4.9 ★", "description": "Top-rated by our valued customers"}
            ]

        return {
            "type": "stats",
            "title": "Key Highlights & Trust",
            "subtitle": f"Why thousands rely on our {category or 'business'} every single day",
            "items": items
        }

    @staticmethod
    def get_default_testimonials_section(business_name: str, category: str = "") -> dict:
        cat_lower = (category or "").lower()
        if any(w in cat_lower for w in ["server", "cloud", "host"]):
            items = [
                {"name": "Vikram Malhotra", "role": "CTO, CloudScale", "rating": 5, "quote": f"{business_name} delivered incredible stability with zero downtime. Deployment was instant and network speeds exceeded all expectations."},
                {"name": "Sneha Sen", "role": "Lead Architect", "rating": 5, "quote": "Rock-solid infrastructure and responsive 24/7 technical support. Truly enterprise grade service."},
                {"name": "Rohan Mehra", "role": "Startup Founder", "rating": 5, "quote": f"Migrating to {business_name} reduced our latency dramatically. Highly recommended for production workloads."}
            ]
        elif any(w in cat_lower for w in ["flower", "florist"]):
            items = [
                {"name": "Pooja Sharma", "role": "Verified Customer", "rating": 5, "quote": f"The floral arrangement from {business_name} was breathtaking! Fresh blooms that stayed vibrant for over a week."},
                {"name": "Amit Verma", "role": "Anniversary Order", "rating": 5, "quote": "Flawless same-day delivery and gorgeous presentation. My wife absolutely loved the bouquet!"},
                {"name": "Kavita Rao", "role": "Event Coordinator", "rating": 5, "quote": f"{business_name} handled our venue floral decor with such artistry and elegance. Truly spectacular."}
            ]
        elif any(w in cat_lower for w in ["sweet", "mithai", "bakery"]):
            items = [
                {"name": "Rajesh Gupta", "role": "Regular Patron", "rating": 5, "quote": f"Authentic taste, rich aroma of pure ghee, and heavenly sweets. {business_name} is our family's favorite for every celebration."},
                {"name": "Neha Kapoor", "role": "Festival Shopper", "rating": 5, "quote": "Ordered custom gift boxes for Diwali and every guest called to compliment the extraordinary flavors."},
                {"name": "Manish Joshi", "role": "Sweet Lover", "rating": 5, "quote": f"Freshness you can taste in every single bite. The craftsmanship at {business_name} is truly unmatched."}
            ]
        elif any(w in cat_lower for w in ["medical", "clinic", "pharma"]):
            items = [
                {"name": "Suresh Singhal", "role": "Local Resident", "rating": 5, "quote": f"{business_name} is our most trusted pharmacy. They always have genuine medicines in stock and provide caring assistance."},
                {"name": "Dr. Sunita Nair", "role": "Healthcare Professional", "rating": 5, "quote": "Reliable, hygienic, and extremely helpful staff. Emergency prescriptions are fulfilled promptly without delay."},
                {"name": "Arjun Saxena", "role": "Caregiver", "rating": 5, "quote": f"Doorstep delivery and patient guidance from {business_name} have been an absolute blessing for our family."}
            ]
        else:
            items = [
                {"name": "Priya Sharma", "role": "Verified Client", "rating": 5, "quote": f"The experience with {business_name} has been phenomenal. Top quality, attentive staff, and outstanding professionalism."},
                {"name": "Rahul Verma", "role": "Repeat Customer", "rating": 5, "quote": "Super impressed by their consistency and attention to detail. Would recommend to anyone without hesitation."},
                {"name": "Ananya Patel", "role": "Community Member", "rating": 5, "quote": f"Fast, friendly, and dependable every time. {business_name} sets the gold standard in {category or 'service'}."}
            ]

        return {
            "type": "testimonials",
            "title": "What Our Customers Say",
            "subtitle": f"Genuine praise from people who experience {business_name} firsthand",
            "items": items
        }

    @staticmethod
    def get_default_faq_section(business_name: str, category: str = "") -> dict:
        cat_lower = (category or "").lower()
        if any(w in cat_lower for w in ["server", "cloud", "host"]):
            items = [
                {"question": "How quickly are dedicated and cloud servers deployed?", "answer": "Most standard server instances are provisioned instantly within 5 to 15 minutes following order confirmation."},
                {"question": "Is DDoS protection and firewall security included?", "answer": "Yes, automated enterprise multi-layer DDoS mitigation and advanced firewall filtering are standard on all servers."},
                {"question": "Do I receive full root and IPMI / KVM access?", "answer": "Absolutely. You get 100% root/administrator access and out-of-band management console control."},
                {"question": "What level of customer and technical support is provided?", "answer": "Our dedicated system engineers provide round-the-clock 24/7/365 assistance via ticket and priority chat."}
            ]
        elif any(w in cat_lower for w in ["flower", "florist"]):
            items = [
                {"question": "How fresh are your flowers and arrangements?", "answer": "We hand-select fresh morning blossoms directly from verified growers every single day to ensure lasting vibrancy."},
                {"question": "Can I place custom orders for specific bouquets or events?", "answer": f"Yes! {business_name} specializes in custom designed bouquets, festive hampers, and full event floral styling."},
                {"question": "Do you provide same-day flower delivery?", "answer": "Yes, we offer express same-day doorstep delivery for orders placed before our afternoon cutoff."},
                {"question": "How can I keep my flowers fresh for longer?", "answer": "Trim stems slightly at an angle, change the vase water every two days, and keep flowers away from direct sunlight."}
            ]
        elif any(w in cat_lower for w in ["sweet", "mithai", "bakery"]):
            items = [
                {"question": "Are your sweets prepared fresh daily?", "answer": "Yes, all our sweets and delicacies are freshly prepared every morning using pure ingredients and traditional recipes."},
                {"question": "Do you accept bulk orders for weddings and festivals?", "answer": f"Yes, {business_name} provides personalized bulk gift boxes and event catering for weddings, corporate gifts, and festivals."},
                {"question": "What is the typical shelf life of your offerings?", "answer": "Dry and roasted varieties typically last 2 to 3 weeks, while milk-based sweets are best enjoyed within 3 to 5 days."},
                {"question": "Do you offer sugar-free or dietary-conscious options?", "answer": "Yes, we craft special sugar-free and dry-fruit-only selections to cater to health-conscious patrons."}
            ]
        elif any(w in cat_lower for w in ["medical", "clinic", "pharma"]):
            items = [
                {"question": "Are all medications and health supplies verified and genuine?", "answer": "100%. We source strictly from authorized pharmaceutical distributors with verified batch certificates."},
                {"question": "Do you offer prescription fulfillment and consultations?", "answer": "Yes, our qualified pharmacists review your prescription carefully and guide you on dosage and instructions."},
                {"question": "Do you provide home delivery for essential medicines?", "answer": "Yes, we offer prompt doorstep delivery across our local coverage area for your convenience."},
                {"question": "What are your operating hours for urgent needs?", "answer": f"{business_name} operates extended daily hours and provides on-call emergency healthcare assistance."}
            ]
        else:
            items = [
                {"question": f"How can I inquire about products or services at {business_name}?", "answer": "You can reach us directly through our Contact form, visit our location, or call our customer service desk."},
                {"question": "Do you provide customized solutions tailored to specific needs?", "answer": "Yes! We work closely with each client to provide personalized recommendations and custom packages."},
                {"question": "What is your commitment to quality and satisfaction?", "answer": "We back every offering with a 100% satisfaction guarantee, ensuring uncompromised standards."},
                {"question": "What are your standard turnaround or delivery times?", "answer": "We prioritize fast, efficient fulfillment and will keep you updated every step of the way."}
            ]

        return {
            "type": "faq",
            "title": "Frequently Asked Questions",
            "subtitle": f"Helpful answers to common questions about {business_name}",
            "items": items
        }

    @staticmethod
    def get_default_cta_section(business_name: str, category: str = "") -> dict:
        return {
            "type": "cta",
            "title": f"Ready to Experience the Best in {category or 'Our Services'}?",
            "subtitle": f"Connect with {business_name} today. We are here to deliver exceptional quality, personalized care, and lasting satisfaction.",
            "cta": "Get in Touch",
            "secondary_cta": "Explore Offerings"
        }

    # ---------------------------------------------------------
    # DATABASE
    # ---------------------------------------------------------

    @staticmethod
    async def get_session_collection():
        return get_database()["website_builder_sessions"]

    @staticmethod
    async def get_project_collection():
        return get_database()["website_projects"]

    @staticmethod
    async def get_website(project_id: str, user_id: str):
        if not ObjectId.is_valid(project_id):
            return None

        collection = await WebsiteBuilderService.get_project_collection()

        doc = await collection.find_one({
            "_id": ObjectId(project_id),
            "user_id": user_id
        })

        if doc:
            return WebsiteProject(**doc)

        return None

    @staticmethod
    async def save_session(session: WebsiteBuilderSession):
        collection = await WebsiteBuilderService.get_session_collection()

        update_data = session.model_dump(
            by_alias=True,
            exclude={"id", "created_at"}
        )

        update_data["updated_at"] = datetime.now(timezone.utc)

        await collection.update_one(
            {"_id": ObjectId(session.id)},
            {"$set": update_data}
        )

    @staticmethod
    async def create_session(user_id: str):
        collection = await WebsiteBuilderService.get_session_collection()

        await collection.update_many(
            {"user_id": user_id, "status": "active"},
            {"$set": {"status": "archived"}}
        )

        greeting_pool = _STEP_FALLBACK_VARIANTS["initial_greeting"]["en"]
        session = WebsiteBuilderSession(
            user_id=user_id,
            current_step=1,
            collected_data={
                "onboarding_step": "business_details"
            },
            messages=[{
                "id": str(uuid.uuid4()),
                "role": "ai",
                "content": random.choice(greeting_pool),
                "type": "text"
            }]
        )

        doc = session.model_dump(by_alias=True, exclude={"id"})
        result = await collection.insert_one(doc)

        session.id = str(result.inserted_id)

        return session

    @staticmethod
    async def get_session(session_id: str, user_id: str):
        if not ObjectId.is_valid(session_id):
            return None

        collection = await WebsiteBuilderService.get_session_collection()

        doc = await collection.find_one({
            "_id": ObjectId(session_id),
            "user_id": user_id
        })

        return WebsiteBuilderSession(**doc) if doc else None

    # ---------------------------------------------------------
    # BRAND KIT
    # ---------------------------------------------------------

    @staticmethod
    async def get_saved_brand(user_id: str, session: WebsiteBuilderSession):
        business_id = session.collected_data.get("business_id")

        if not business_id:
            try:
                business = await BusinessService.get_business_by_owner(user_id)

                if business:
                    business_id = str(business.id)
                    session.collected_data["business_id"] = business_id

                    if not session.collected_data.get("Business Name"):
                        session.collected_data["Business Name"] = business.business_name

                    if not session.collected_data.get("Business Category"):
                        session.collected_data["Business Category"] = business.business_category

            except Exception:
                logger.exception("Could not retrieve business profile")

        if not business_id:
            return None

        try:
            brand = await get_brand_kit(get_database(), str(business_id))

            if not brand:
                return None

            if isinstance(brand, dict):
                brand_data = dict(brand)
            else:
                brand_data = brand.model_dump(
                    by_alias=True,
                    exclude={"id"}
                )

            brand_data.pop("_id", None)
            brand_data.pop("id", None)

            session.collected_data["Brand Guidelines"] = brand_data

            if brand_data.get("logo_url"):
                session.collected_data["saved_brand_logo"] = brand_data["logo_url"]

            return brand_data

        except Exception:
            logger.exception("Brand Kit lookup failed")
            return None

    # ---------------------------------------------------------
    # CHAT MESSAGE HELPERS
    # ---------------------------------------------------------

    @staticmethod
    def add_ai_message(
        session,
        content: str,
        message_type: str = "text",
        options: list = None,
        data: dict = None
    ):
        message = {
            "id": str(uuid.uuid4()),
            "role": "ai",
            "content": content,
            "type": message_type
        }

        if options:
            message["options"] = options

        if data:
            message["data"] = data

        session.messages.append(message)

    @staticmethod
    def add_user_message(session, content: str):
        session.messages.append({
            "id": str(uuid.uuid4()),
            "role": "user",
            "content": content
        })

    # ---------------------------------------------------------
    # ONBOARDING FLOW
    # ---------------------------------------------------------

    @staticmethod
    async def process_chat(
        session_id: str,
        user_id: str,
        message: str,
        language: str = None,
        data: dict = None
    ):

        session = await WebsiteBuilderService.get_session(
            session_id,
            user_id
        )

        if not session:
            raise HTTPException(status_code=404, detail="Session not found")

        data = data or {}
        action = data.get("action")

        incoming_logo = data.get("base64") or data.get("logo") or data.get("logoUrl")
        if incoming_logo and action not in ("remove_logo", "generate_logo", "monogram_logo", "skip_logo"):
            session.collected_data["Logo"] = incoming_logo
            session.collected_data["logo_status"] = "uploaded"

        session_lang = getattr(session, "language", None) or "en"
        base_lang = session_lang if (session_lang != "en" and (not language or str(language).lower() in ("english", "en"))) else (language or session_lang)
        lang = WebsiteBuilderService.detect_language_mode(
            message,
            base_lang
        )
        # Preserve established local language when user clicks UI quick-action buttons
        if action and lang == "en" and session_lang != "en":
            lang = session_lang
        session.language = lang

        lower_msg = message.lower().strip()
        build_phrases = [
            "build the website", "build website", "build", "generate website",
            "generate", "bana do", "website bana do", "make website",
            "website banao", "create website", "shuru karo", "banao",
            "direct banao", "confirm & generate website", "build_directly", "build directly",
            "direct website banao", "direct bana do", "सीधे वेबसाइट बनाएं",
            "वेबसाइट बना दो", "वेबसाइट बनाएं", "वेबसाइट बनाओ", "बना दो", "बनाएं",
            "सीधे वेबसाइट बनाएं", "शुरू करें", "तैयार है"
        ]
        is_build_intent = (
            action in ["generate", "build_directly"]
            or lower_msg in build_phrases
            or any(lower_msg.startswith(p) for p in [
                "build the website", "website bana do", "bana do", "website banao",
                "वेबसाइट बना दो", "वेबसाइट बनाएं", "सीधे वेबसाइट बनाएं"
            ])
        )

        b_name = session.collected_data.get("Business Name")
        b_cat = session.collected_data.get("Business Category")

        if is_build_intent and b_name and b_cat:
            WebsiteBuilderService.add_user_message(session, message)

            if not session.collected_data.get("Logo"):
                theme = WebsiteBuilderService.resolve_palette(category=b_cat)
                session.collected_data["Logo"] = WebsiteBuilderService.generate_dynamic_logo(
                    b_name, b_cat, theme["primary"]
                )
                session.collected_data["logo_status"] = "available"

            if not session.collected_data.get("selected_template_name"):
                session.collected_data["selected_template_name"] = "Modern Showcase"
                session.selected_template = "modern-showcase-1"

            return await WebsiteBuilderService.generate_website(session, user_id)

        if is_build_intent and not b_name:
            WebsiteBuilderService.add_user_message(session, message)
            session.collected_data["wants_fast_build"] = True
            session.collected_data["onboarding_step"] = "business_name"
            session.current_step = 2
            ask_name_msg = (
                "Almost ready to build! What is the name of your business or shop?"
                if lang == "en" else
                "Website banane ke liye bas ek cheez chahiye! Aapki dukaan ya business ka kya naam hai?"
                if lang == "hinglish" else
                "वेबसाइट बनाने के लिए बस एक जानकारी चाहिए! आपके व्यवसाय या दुकान का क्या नाम है?"
            )
            await WebsiteBuilderService.reply(session, ask_name_msg)
            await WebsiteBuilderService.save_session(session)
            return type("Result", (), {
                "message": session.messages[-1]["content"],
                "quick_actions": [],
                "session": session
            })

        if action == "select_template":
            template_id = data.get("templateId") or data.get("template_id")
            template_name = data.get("templateName") or data.get("template_name") or str(template_id or "Custom Template")

            session.selected_template = str(template_id or "custom-template")
            session.collected_data["selected_template_id"] = str(template_id or "custom-template")
            session.collected_data["selected_template_name"] = template_name

            session.current_step = 5
            session.collected_data["onboarding_step"] = "industry_details"

            WebsiteBuilderService.add_user_message(session, template_name)
            await WebsiteBuilderService.ask_industry_question(session)
            await WebsiteBuilderService.save_session(session)

            return type("Result", (), {
                "message": session.messages[-1]["content"],
                "quick_actions": [],
                "session": session
            })

        if action == "upload_logo":
            logo_base64 = data.get("base64") or data.get("logo") or data.get("logoUrl")
            WebsiteBuilderService.add_user_message(session, message or "I uploaded my logo")
            b_name_local = session.collected_data.get("Business Name", "Brand")
            current_step_name = session.collected_data.get("onboarding_step", "business_details")

            if logo_base64:
                session.collected_data["Logo"] = logo_base64
                session.collected_data["logo_status"] = "uploaded"

                target_proj_id = session.website_project_id or data.get("siteId") or data.get("site_id")
                if target_proj_id and ObjectId.is_valid(str(target_proj_id)):
                    p_coll = await WebsiteBuilderService.get_project_collection()
                    existing_proj = await p_coll.find_one({
                        "_id": ObjectId(str(target_proj_id)),
                        "user_id": user_id,
                    })
                    if existing_proj:
                        session.website_project_id = str(existing_proj["_id"])
                        updated_pages = existing_proj.get("pages") or []
                        updated_wd = dict(existing_proj.get("website_data") or {})
                        wd_pages = updated_wd.get("pages") or updated_pages

                        for page_list in (updated_pages, wd_pages):
                            if isinstance(page_list, list):
                                for pg in page_list:
                                    if isinstance(pg, dict) and isinstance(pg.get("sections"), list):
                                        for sec in pg["sections"]:
                                            if isinstance(sec, dict) and sec.get("type") in ("navbar", "footer"):
                                                sec["logo"] = logo_base64

                        updated_wd["logo"] = logo_base64
                        updated_wd["pages"] = wd_pages

                        await p_coll.update_one(
                            {"_id": ObjectId(str(target_proj_id)), "user_id": user_id},
                            {
                                "$set": {
                                    "logo": logo_base64,
                                    "pages": updated_pages,
                                    "website_data": updated_wd,
                                    "updated_at": datetime.now(timezone.utc),
                                },
                                "$inc": {"version": 1},
                            },
                        )

                    session.collected_data["onboarding_step"] = "generated"
                    session.current_step = 8
                    ack_live = (
                        f"Your logo for {b_name_local} has been uploaded and automatically applied to your website header & footer!"
                        if lang == "en" else
                        f"Aapki dukaan '{b_name_local}' ka logo upload hokar website ke header aur footer me apne aap set ho gaya hai!"
                        if lang == "hinglish" else
                        f"आपकी दुकान '{b_name_local}' का लोगो अपलोड होकर वेबसाइट के हेडर और फुटर में अपने आप सेट हो गया है!"
                    )
                    await WebsiteBuilderService.reply(session, ack_live)
                elif current_step_name in ("logo_check", "confirmation") or int(getattr(session, "current_step", 1) or 1) >= 6:
                    session.collected_data["onboarding_step"] = "confirmation"
                    session.current_step = 7

                    ack_msg = (
                        f"Your logo for {b_name_local} has been uploaded successfully!"
                        if lang == "en" else
                        f"Aapki dukaan '{b_name_local}' ka logo upload ho gaya hai!"
                        if lang == "hinglish" else
                        f"आपकी दुकान '{b_name_local}' का लोगो सफलतापूर्वक अपलोड हो गया है!"
                    )
                    await WebsiteBuilderService.reply(session, ack_msg)
                    await WebsiteBuilderService.show_confirmation_summary(session)
                else:
                    ack_early = (
                        f"Great! Your logo has been attached and will automatically be placed on your {b_name_local} website once generated."
                        if lang == "en" else
                        "Bahut badhiya! Aapka logo save ho gaya hai aur website generate hote hi apne aap header aur footer me set ho jayega."
                        if lang == "hinglish" else
                        "बहुत बढ़िया! आपका लोगो सेव हो गया है और वेबसाइट बनते ही अपने आप हेडर और फुटर में लग जाएगा।"
                    )
                    await WebsiteBuilderService.reply(session, ack_early)
            else:
                session.collected_data["onboarding_step"] = "logo_check"
                session.current_step = 6
                upload_prompt = (
                    f"Please select and upload your logo file for {b_name_local}:"
                    if lang == "en" else
                    f"Kripya niche button par click karke '{b_name_local}' ka logo upload karein:"
                    if lang == "hinglish" else
                    f"कृपया नीचे बटन पर क्लिक करके '{b_name_local}' का लोगो अपलोड करें:"
                )
                await WebsiteBuilderService.reply(session, upload_prompt, options=[
                    {"label": "📁 Upload Logo File", "action": "upload_logo"},
                    {"label": "✨ Auto-Generate AI Logo", "action": "generate_logo"}
                ])

            await WebsiteBuilderService.save_session(session)
            return type("Result", (), {
                "message": session.messages[-1]["content"],
                "quick_actions": session.messages[-1].get("options", []),
                "session": session
            })

        if action == "remove_logo":
            session.collected_data.pop("Logo", None)
            session.collected_data.pop("logo_status", None)
            await WebsiteBuilderService.save_session(session)
            return type("Result", (), {
                "message": session.messages[-1]["content"] if session.messages else "Custom logo removed.",
                "quick_actions": [],
                "session": session
            })

        if action == "use_saved_logo":
            WebsiteBuilderService.add_user_message(session, message or "Use Saved Logo")
            brand = await WebsiteBuilderService.get_saved_brand(user_id, session)
            saved_logo = (brand or {}).get("logo_url")

            if saved_logo:
                session.collected_data["Logo"] = saved_logo
                session.collected_data["logo_status"] = "available"
            else:
                b_name_local = session.collected_data.get("Business Name", "Brand")
                b_cat_local = session.collected_data.get("Business Category", "Business")
                theme = WebsiteBuilderService.resolve_palette(category=b_cat_local)
                session.collected_data["Logo"] = WebsiteBuilderService.generate_dynamic_logo(
                    b_name_local, b_cat_local, theme["primary"]
                )
                session.collected_data["logo_status"] = "available"

            session.collected_data["onboarding_step"] = "confirmation"
            session.current_step = 7

            await WebsiteBuilderService.show_confirmation_summary(session)
            await WebsiteBuilderService.save_session(session)

            return type("Result", (), {
                "message": session.messages[-1]["content"],
                "quick_actions": session.messages[-1].get("options", []),
                "session": session
            })

        if action in ["generate_logo", "monogram_logo", "skip_logo"]:
            WebsiteBuilderService.add_user_message(session, message or "Generate AI Logo")
            b_name_local = session.collected_data.get("Business Name", "Brand")
            b_cat_local = session.collected_data.get("Business Category", "Business")
            theme = WebsiteBuilderService.resolve_palette(category=b_cat_local)

            session.collected_data["Logo"] = WebsiteBuilderService.generate_dynamic_logo(
                b_name_local, b_cat_local, theme["primary"]
            )
            session.collected_data["logo_status"] = "available"
            session.collected_data["onboarding_step"] = "confirmation"
            session.current_step = 7

            ack_gen = (
                f"Generated a custom logo for {b_name_local}!"
                if lang == "en" else
                f"Maine aapki dukaan '{b_name_local}' ke liye ek stylish logo generate kar diya hai!"
                if lang == "hinglish" else
                f"मैंने आपकी दुकान '{b_name_local}' के लिए नया लोगो तैयार कर दिया है!"
            )
            await WebsiteBuilderService.reply(session, ack_gen)
            await WebsiteBuilderService.show_confirmation_summary(session)
            await WebsiteBuilderService.save_session(session)

            return type("Result", (), {
                "message": session.messages[-1]["content"],
                "quick_actions": session.messages[-1].get("options", []),
                "session": session
            })

        if action == "generate":
            WebsiteBuilderService.add_user_message(session, message)
            return await WebsiteBuilderService.generate_website(session, user_id)

        WebsiteBuilderService.add_user_message(session, message)

        extracted = await WebsiteBuilderService.extract_business_details_smart(
            message,
            session.collected_data,
            session.collected_data.get("onboarding_step", "business_details"),
        )
        extracted_is_correction = bool(extracted.pop("_is_correction", False))

        for key, value in extracted.items():
            if value:
                session.collected_data[key] = value

        # Sync any extracted location/contact/tagline into industry_details for site generation
        extra_context_parts = [
            f"{lbl}: {session.collected_data[k]}"
            for k, lbl in [("Location", "Location"), ("Phone", "Phone"), ("Email", "Email"), ("Tagline", "Tagline")]
            if session.collected_data.get(k)
        ]
        if extra_context_parts and not session.collected_data.get("industry_details"):
            session.collected_data["industry_details"] = " | ".join(extra_context_parts)

        step = session.collected_data.get(
            "onboarding_step",
            "business_details"
        )

        # Conversational guard: handle greetings, help questions, or thank-yous warmly at ANY step
        # without misclassifying them as business names/categories or repeating identical static lines.
        if not action:
            conv_kind = WebsiteChatAssistant.classify_conversational_intent(
                message,
                step,
                session.collected_data,
            )
            has_new_facts = bool(
                extracted.get("Business Name")
                or extracted.get("Products/Services")
                or (extracted.get("Business Category") and step == "business_details")
            )
            if conv_kind in ("greeting", "thanks_ack", "pause_listen") or (conv_kind == "question_help" and not has_new_facts):
                friendly_ans = await WebsiteChatAssistant.answer_conversational(
                    session=session,
                    user_message=message,
                    conv_kind=conv_kind,
                    step=step,
                    sub_step=session.collected_data.get("sub_step", "category"),
                    lang=lang,
                )
                keep_options = None
                if step == "design_choice":
                    keep_options = WebsiteBuilderService._get_design_options(lang)
                elif step == "confirmation":
                    keep_options = (
                        [
                            {"label": "🚀 Website Bana Do", "action": "generate"},
                            {"label": "📝 Details Add Karein", "action": "add_page_content"},
                            {"label": "Details Badlein", "action": "edit_details"},
                        ]
                        if lang == "hinglish"
                        else [
                            {"label": "🚀 वेबसाइट बनाएं", "action": "generate"},
                            {"label": "📝 पेज विवरण जोड़ें", "action": "add_page_content"},
                            {"label": "विवरण बदलें", "action": "edit_details"},
                        ]
                        if lang == "hi"
                        else [
                            {"label": "🚀 Build the Website", "action": "generate"},
                            {"label": "📝 Add Specific Page Details", "action": "add_page_content"},
                            {"label": "Edit Details", "action": "edit_details"},
                        ]
                    )
                WebsiteBuilderService.add_ai_message(session, friendly_ans, options=keep_options)
                await WebsiteBuilderService.save_session(session)
                return type("Result", (), {
                    "message": session.messages[-1]["content"],
                    "quick_actions": session.messages[-1].get("options", []),
                    "session": session
                })

        # STEP 1
        if step == "business_details":
            if WebsiteBuilderService.is_greeting(message):
                greet_msg = WebsiteBuilderService.get_localized_text("initial_greeting", lang)
                await WebsiteBuilderService.reply(
                    session,
                    greet_msg,
                    step_key="initial_greeting",
                    step_goal="Greet the user warmly and ask what business they run and what products/services they offer",
                    user_message=message,
                    personalize=True,
                )
                await WebsiteBuilderService.save_session(session)
                return type("Result", (), {
                    "message": session.messages[-1]["content"],
                    "quick_actions": [],
                    "session": session
                })

            sub_step = session.collected_data.get("sub_step", "category")

            if sub_step == "products_services":
                existing_cat = session.collected_data.get("Business Category")
                is_bad_cat = existing_cat in ["Hii", "Hi", "Hello", "Hey", "", None]
                lower_m = message.lower().strip()

                is_explicit_correction = extracted_is_correction or bool(
                    re.search(r"\b(?:no|not|nahi|nhi|actually|galat|wrong|badal do|instead|nahi balki|i meant)\b", lower_m)
                ) or any(lower_m.startswith(p) for p in [
                    "i have a", "i run a", "we run a", "meri dukaan", "mera business", "humara business"
                ])

                if is_explicit_correction or is_bad_cat:
                    cat_in_prod = extracted.get("Business Category") or WebsiteBuilderService.detect_business_category(message)
                    if cat_in_prod and (cat_in_prod != existing_cat or is_bad_cat):
                        session.collected_data["Business Category"] = cat_in_prod
                        if not extracted.get("Products/Services"):
                            session.collected_data["sub_step"] = "products_services"
                            ask_prod_msg = WebsiteBuilderService.get_localized_text(
                                "got_category_ask_products",
                                lang,
                                category=cat_in_prod
                            )
                            await WebsiteBuilderService.reply(
                                session,
                                ask_prod_msg,
                                step_key="got_category_ask_products",
                                step_goal=f"Warmly acknowledge their {cat_in_prod} business and ask what specific products or services they offer",
                                user_message=message,
                                personalize=True,
                            )
                            await WebsiteBuilderService.save_session(session)
                            return type("Result", (), {
                                "message": session.messages[-1]["content"],
                                "quick_actions": [],
                                "session": session
                            })

                if extracted.get("Products/Services"):
                    products = str(extracted["Products/Services"]).strip(" .")
                else:
                    candidate = message.strip()
                    clean_prod = re.sub(
                        r"^(i sell|we sell|selling|i offer|we offer|services are|products are|we do|i do|everything related to|everything related|hamare paas|hum bechte hain)\s+",
                        "",
                        candidate,
                        flags=re.I
                    ).strip(" .")
                    products = clean_prod if clean_prod else candidate

                session.collected_data["Products/Services"] = products

                # If user already gave Business Name in the same message (or earlier), jump to Step 3 directly
                known_name = session.collected_data.get("Business Name")
                if known_name:
                    session.collected_data["onboarding_step"] = "design_choice"
                    session.current_step = 3
                    if session.collected_data.get("wants_fast_build"):
                        return await WebsiteBuilderService.generate_website(session, user_id)
                    meet_msg = WebsiteBuilderService.get_localized_text("nice_to_meet", lang, name=known_name)
                    await WebsiteBuilderService.reply(session, meet_msg, options=WebsiteBuilderService._get_design_options(lang))
                    await WebsiteBuilderService.save_session(session)
                    return type("Result", (), {
                        "message": session.messages[-1]["content"],
                        "quick_actions": session.messages[-1].get("options", []),
                        "session": session
                    })

                session.collected_data["onboarding_step"] = "business_name"
                session.current_step = 2

                if session.collected_data.get("wants_fast_build"):
                    ask_name_msg = (
                        "Almost ready to build! What is the name of your business or shop?"
                        if lang == "en" else
                        "Website banane ke liye bas ek aakhri cheez! Apni dukaan ya business ka naam bata dijiye:"
                        if lang == "hinglish" else
                        "वेबसाइट तैयार करने के लिए बस एक जानकारी चाहिए! अपनी दुकान या व्यवसाय का नाम बताएं:"
                    )
                else:
                    ask_name_msg = WebsiteBuilderService.get_localized_text("ask_name", lang)

                await WebsiteBuilderService.reply(
                    session,
                    ask_name_msg,
                    step_key="ask_name",
                    step_goal="Warmly acknowledge the products/services they shared and ask for their business or shop name",
                    user_message=message,
                    personalize=True,
                )
                await WebsiteBuilderService.save_session(session)
                return type("Result", (), {
                    "message": session.messages[-1]["content"],
                    "quick_actions": [],
                    "session": session
                })

            else:
                category = (
                    extracted.get("Business Category")
                    or WebsiteBuilderService.detect_business_category(message)
                    or session.collected_data.get("Business Category")
                )

                if not category or category in ["Hii", "Hi", "Hello", "Hey"]:
                    ask_cat_msg = WebsiteBuilderService.get_localized_text("ask_category", lang)
                    await WebsiteBuilderService.reply(
                        session,
                        ask_cat_msg,
                        step_key="ask_category",
                        step_goal="Politely help the user share their business category/type with relatable examples",
                        user_message=message,
                        personalize=True,
                    )
                else:
                    session.collected_data["Business Category"] = category
                    products = extracted.get("Products/Services") or session.collected_data.get("Products/Services")
                    known_name = extracted.get("Business Name") or session.collected_data.get("Business Name")

                    if not products:
                        session.collected_data["sub_step"] = "products_services"
                        ask_prod_msg = WebsiteBuilderService.get_localized_text(
                            "got_category_ask_products",
                            lang,
                            category=category
                        )
                        await WebsiteBuilderService.reply(
                            session,
                            ask_prod_msg,
                            step_key="got_category_ask_products",
                            step_goal=f"Enthusiastically acknowledge their {category} business and ask what products or services they offer",
                            user_message=message,
                            personalize=True,
                        )
                    elif known_name:
                        session.collected_data["Products/Services"] = products
                        session.collected_data["Business Name"] = known_name
                        session.collected_data["onboarding_step"] = "design_choice"
                        session.current_step = 3
                        if session.collected_data.get("wants_fast_build"):
                            return await WebsiteBuilderService.generate_website(session, user_id)
                        meet_msg = WebsiteBuilderService.get_localized_text("nice_to_meet", lang, name=known_name)
                        await WebsiteBuilderService.reply(
                            session,
                            meet_msg,
                            options=WebsiteBuilderService._get_design_options(lang),
                            step_key="nice_to_meet",
                            step_goal=f"Greet {known_name} warmly and ask if they want 3 design recommendations or direct build",
                            user_message=message,
                            personalize=True,
                        )
                    else:
                        session.collected_data["Products/Services"] = products
                        session.collected_data["onboarding_step"] = "business_name"
                        session.current_step = 2

                        ask_name_msg = WebsiteBuilderService.get_localized_text("ask_name", lang)
                        await WebsiteBuilderService.reply(
                            session,
                            ask_name_msg,
                            step_key="ask_name",
                            step_goal=f"Acknowledge their {category} details warmly and ask what name they want on the website",
                            user_message=message,
                            personalize=True,
                        )

        # STEP 2
        elif step == "business_name":
            msg_lower = message.lower().strip()
            is_cat_phrase = bool(
                re.match(r"^(?:no|not|nahi|nhi|actually|i mean|badal|wrong|galat)\b", msg_lower)
            ) or any(
                msg_lower.startswith(p) for p in [
                    "i run a", "i have a", "we run a", "meri dukaan", "mera business", "humara business"
                ]
            )

            if is_cat_phrase:
                cat_in_msg = WebsiteBuilderService.detect_business_category(message)
                if cat_in_msg:
                    session.collected_data["Business Category"] = cat_in_msg
                    ask_name_msg = WebsiteBuilderService.get_localized_text("ask_name", lang)
                    got_text = (
                        f"Got it! You run a {cat_in_msg}. "
                        if lang == "en" else
                        f"Samajh gaya! Aapka {cat_in_msg} ka business hai. "
                        if lang == "hinglish" else
                        f"समझ गया! आपका {cat_in_msg} का व्यवसाय है। "
                    )
                    await WebsiteBuilderService.reply(session, got_text + ask_name_msg)
                    await WebsiteBuilderService.save_session(session)
                    return type("Result", (), {
                        "message": session.messages[-1]["content"],
                        "quick_actions": [],
                        "session": session
                    })

            name = extracted.get("Business Name")

            if not name:
                candidate = message.strip()
                cleaned = re.sub(
                    r"^(my business name is|business name is|shop name is|store name is|it is called|it's called|it is|it's|called|name is|naam hai|dukaan ka naam)\s+",
                    "",
                    candidate,
                    flags=re.I
                ).strip(" .'")
                cleaned = re.sub(r"\s+(hai|he)$", "", cleaned, flags=re.I).strip(" .'")

                stopwords_name = {"i need", "i want", "website", "shop", "business", "no", "yes", "ok", "banao", "chahiye"}
                if (
                    len(cleaned) >= 2
                    and len(cleaned) <= 80
                    and cleaned.lower() not in stopwords_name
                ):
                    name = cleaned

            if not name:
                retry_name_msg = WebsiteBuilderService.get_localized_text("ask_name_retry", lang)
                await WebsiteBuilderService.reply(
                    session,
                    retry_name_msg,
                    step_key="ask_name_retry",
                    step_goal="Gently ask the user for just their business or shop name to display on the website",
                    user_message=message,
                    personalize=True,
                )
            else:
                session.collected_data["Business Name"] = name

                curr_cat = session.collected_data.get("Business Category")
                if not curr_cat or curr_cat in ["Hii", "Hi", "Hello", "Hey", "Business", "Shop", "None"]:
                    cat_from_name = WebsiteBuilderService.detect_business_category(name)
                    if cat_from_name:
                        session.collected_data["Business Category"] = cat_from_name

                wants_fast = session.collected_data.get("wants_fast_build") or any(
                    w in message.lower() for w in ["build", "banao", "generate", "bana do", "direct"]
                )

                if wants_fast:
                    b_cat_local = session.collected_data.get("Business Category", "Business")
                    if not session.collected_data.get("Logo"):
                        theme = WebsiteBuilderService.resolve_palette(category=b_cat_local)
                        session.collected_data["Logo"] = WebsiteBuilderService.generate_dynamic_logo(
                            name, b_cat_local, theme["primary"]
                        )
                        session.collected_data["logo_status"] = "available"
                    if not session.collected_data.get("selected_template_name"):
                        session.collected_data["selected_template_name"] = f"{b_cat_local} Modern Pro"
                        session.selected_template = f"{b_cat_local.lower().replace(' ', '-')}-pro"

                    return await WebsiteBuilderService.generate_website(session, user_id)

                session.collected_data["onboarding_step"] = "design_choice"
                session.current_step = 3

                meet_msg = WebsiteBuilderService.get_localized_text("nice_to_meet", lang, name=name)
                await WebsiteBuilderService.reply(
                    session,
                    meet_msg,
                    options=WebsiteBuilderService._get_design_options(lang),
                    step_key="nice_to_meet",
                    step_goal=f"Greet {name} warmly and ask if they'd like 3 tailored design options or to build directly",
                    user_message=message,
                    personalize=True,
                )

        # STEP 3
        elif step == "design_choice":
            msg_low = message.lower().strip()
            wants_recommend = (
                action == "recommend"
                or any(w in msg_low for w in ["recommend", "design", "designs", "template", "templates", "dikhao", "options", "suggestions"])
            )

            if wants_recommend:
                return await WebsiteBuilderService.generate_recommendations(session)

            has_negation_or_pause = bool(
                re.search(r"\b(?:no|not|nahi|nhi|na|mat|ruk|ruko|wait|stop|hold|suno|change|badal|edit)\b", msg_low)
            )
            wants_direct_build = (
                action in ["build_directly", "generate"]
                or (
                    not has_negation_or_pause
                    and any(w in msg_low for w in [
                        "direct", "build", "banao", "bana do", "seedha", "create website",
                        "generate", "yes", "haan", "ok", "start", "shuru"
                    ])
                )
            )

            if not wants_direct_build:
                # User wants to talk, clarify, or update details instead of immediately generating!
                b_name_cur = session.collected_data.get("Business Name", "your business")
                await WebsiteBuilderService.reply(
                    session,
                    f"Bilkul, main sun raha hoon! Batayein {b_name_cur} ke baare mein aapko kya update karna hai — ya jab ready hon tab design option choose kar sakte hain.",
                    options=WebsiteBuilderService._get_design_options(lang),
                    step_key="design_choice_clarify",
                    step_goal=(
                        f"Politely listen to what the user wants to adjust or discuss about '{b_name_cur}', "
                        "confirm any updated details if they mentioned them, and keep design options handy without building prematurely"
                    ),
                    user_message=message,
                    personalize=True,
                )
                await WebsiteBuilderService.save_session(session)
                return type("Result", (), {
                    "message": session.messages[-1]["content"],
                    "quick_actions": session.messages[-1].get("options", []),
                    "session": session
                })

            b_name_local = session.collected_data.get("Business Name", "My Business")
            b_cat_local = session.collected_data.get("Business Category", "Business")

            if not session.collected_data.get("Logo"):
                theme = WebsiteBuilderService.resolve_palette(category=b_cat_local)
                session.collected_data["Logo"] = WebsiteBuilderService.generate_dynamic_logo(
                    b_name_local, b_cat_local, theme["primary"]
                )
                session.collected_data["logo_status"] = "available"

            session.collected_data["selected_template_name"] = f"{b_cat_local} Modern Pro"
            session.collected_data["selected_template_id"] = f"{b_cat_local.lower().replace(' ', '-')}-pro"
            session.selected_template = f"{b_cat_local.lower().replace(' ', '-')}-pro"

            return await WebsiteBuilderService.generate_website(session, user_id)

        # STEP 4
        elif step == "template_selection":
            recs = session.recommendations or []
            matched = None

            for rec in recs:
                rec_name = rec.get("name", "").lower()
                rec_id = rec.get("id", "").lower()
                if rec_name in lower_msg or rec_id in lower_msg:
                    matched = rec
                    break

            if not matched and recs:
                if "1" in message or "first" in lower_msg or "pahla" in lower_msg:
                    matched = recs[0]
                elif ("2" in message or "second" in lower_msg or "doosra" in lower_msg) and len(recs) > 1:
                    matched = recs[1]
                elif ("3" in message or "third" in lower_msg or "teesra" in lower_msg) and len(recs) > 2:
                    matched = recs[2]
                else:
                    matched = recs[0]

            if matched:
                session.selected_template = str(matched["id"])
                session.collected_data["selected_template_id"] = str(matched["id"])
                session.collected_data["selected_template_name"] = str(matched["name"])
            else:
                clean_choice = message.strip()
                session.collected_data["selected_template_name"] = clean_choice or "Custom Modern"

            session.collected_data["onboarding_step"] = "industry_details"
            session.current_step = 5
            await WebsiteBuilderService.ask_industry_question(session)

        # STEP 5
        elif step == "industry_details":
            session.collected_data["industry_details"] = message.strip()
            session.collected_data["onboarding_step"] = "logo_check"
            session.current_step = 6
            await WebsiteBuilderService.ask_logo_question(session, user_id=user_id)

        # STEP 6
        elif step == "logo_check":
            lower_msg_local = message.lower().strip()
            b_name_local = session.collected_data.get("Business Name", "Brand")
            b_cat_local = session.collected_data.get("Business Category", "Business")
            theme = WebsiteBuilderService.resolve_palette(category=b_cat_local)

            wants_saved = any(
                w in lower_msg_local for w in ["use saved", "saved logo", "purana", "brand kit wala", "brand kit logo"]
            )
            saved_logo = session.collected_data.get("saved_brand_logo")
            if wants_saved and saved_logo:
                session.collected_data["Logo"] = saved_logo
                session.collected_data["logo_status"] = "available"
                session.collected_data["onboarding_step"] = "confirmation"
                session.current_step = 7
                await WebsiteBuilderService.show_confirmation_summary(session)
                await WebsiteBuilderService.save_session(session)
                return type("Result", (), {
                    "message": session.messages[-1]["content"],
                    "quick_actions": session.messages[-1].get("options", []),
                    "session": session
                })

            has_negation = any(
                neg in lower_msg_local for neg in [
                    "nahi", "nhi", "no", "not", "dont", "don't", "na", "without", "bina", "kuch nahi", "koi nahi"
                ]
            )
            wants_generate = (
                has_negation
                or any(
                    w in lower_msg_local for w in [
                        "generate", "bana do", "banao", "make", "create", "ai logo",
                        "monogram", "skip", "continue", "naya", "new", "kardo", "auto"
                    ]
                )
            )

            user_has_logo = (
                not wants_generate
                and any(
                    w in lower_msg_local for w in [
                        "have", "upload", "paas hai", "hai logo", "mera logo", "file", "haan hai", "yes i have", "mere paas"
                    ]
                )
            )

            if user_has_logo:
                upload_prompt = (
                    f"Great! Please click below to upload your logo file for {b_name_local}, or click generate if you'd like a new one:"
                    if lang == "en" else
                    f"Bahut badiya! Kripya niche button par click karke '{b_name_local}' ka logo upload karein, ya naya AI logo generate karein:"
                    if lang == "hinglish" else
                    f"बहुत बढ़िया! कृपया नीचे बटन पर क्लिक करके '{b_name_local}' का लोगो अपलोड करें, या नया लोगो बनाएं:"
                )
                await WebsiteBuilderService.reply(session, upload_prompt, options=[
                    {"label": "📁 Upload Logo File", "action": "upload_logo"},
                    {"label": "✨ Auto-Generate AI Logo", "action": "generate_logo"}
                ])

            elif action == "open_brand_kit" or "brand kit" in lower_msg_local:
                brand_help = (
                    "You can design a logo in Brand Kit, or click below to generate an instant styled logo."
                    if lang == "en" else
                    "Aap Brand Kit me logo bana sakte hain, ya niche click karke instant AI logo ke saath continue kar sakte hain."
                    if lang == "hinglish" else
                    "आप ब्रांड किट में लोगो बना सकते हैं, या नीचे क्लिक करके तुरंत नया लोगो बना सकते हैं।"
                )
                await WebsiteBuilderService.reply(
                    session,
                    brand_help,
                    options=[
                        {"label": "✨ Auto-Generate AI Logo", "action": "generate_logo"},
                        {"label": "⚡ Monogram Logo", "action": "monogram_logo"}
                    ]
                )

            else:
                session.collected_data["Logo"] = WebsiteBuilderService.generate_dynamic_logo(
                    b_name_local, b_cat_local, theme["primary"]
                )
                session.collected_data["logo_status"] = "generated"
                session.collected_data["onboarding_step"] = "confirmation"
                session.current_step = 7

                ack_gen = (
                    f"Generated a custom logo for {b_name_local}!"
                    if lang == "en" else
                    f"Maine aapki dukaan '{b_name_local}' ke liye ek stylish naya logo generate kar diya hai!"
                    if lang == "hinglish" else
                    f"मैंने आपकी दुकान '{b_name_local}' के लिए नया लोगो तैयार कर दिया है!"
                )
                await WebsiteBuilderService.reply(session, ack_gen)
                await WebsiteBuilderService.show_confirmation_summary(session)

        # STEP 7
        elif step == "confirmation":
            confirm_keywords = ["yes", "confirm", "build", "generate", "haan", "banao", "bana do", "theek hai", "ready", "shuru"]
            if action == "generate" or any(w in lower_msg for w in confirm_keywords):
                return await WebsiteBuilderService.generate_website(session, user_id)

            if action == "add_page_content" or any(w in lower_msg for w in ["content", "story", "details", "mission", "hours", "address", "phone"]):
                session.collected_data["onboarding_step"] = "page_content_details"
                await WebsiteBuilderService.reply(
                    session,
                    "What specific details would you like to feature on your pages? For example, your story/mission for About, specialized offerings, or opening hours."
                )

            elif action == "edit_details":
                session.collected_data["onboarding_step"] = "industry_details"
                await WebsiteBuilderService.ask_industry_question(session)

            else:
                await WebsiteBuilderService.show_confirmation_summary(session)

        elif step == "page_content_details":
            session.collected_data["custom_page_content"] = message.strip()
            session.collected_data["onboarding_step"] = "confirmation"
            await WebsiteBuilderService.show_confirmation_summary(session)

        # GENERATED WEBSITE EDITING
        elif step == "generated":
            if session.website_project_id:
                project = await WebsiteBuilderService.get_website(
                    str(session.website_project_id),
                    user_id
                )
                if project:
                    current_site_data = getattr(project, "website_data", None) or {
                        "business_name": project.business_name,
                        "pages": project.pages,
                        "theme": getattr(project, "theme", {})
                    }
                    edit_res = await WebsiteBuilderService.apply_website_edit(
                        user_id=user_id,
                        session_id=str(session.id),
                        instruction=message,
                        current_state=current_site_data
                    )
                    reply_msg = edit_res.get("message") or "I have updated the website according to your instruction."
                    await WebsiteBuilderService.reply(
                        session,
                        reply_msg,
                        user_message=message,
                        step_key="post_gen_edit",
                        step_goal="Confirm the website update warmly and invite further tweaks",
                        personalize=False,
                    )
                else:
                    await WebsiteBuilderService.reply(
                        session,
                        "Your website is ready! Feel free to ask me anytime to update its images, colors, layout, fonts, or text.",
                        user_message=message,
                        step_key="generated_ready",
                        step_goal="Let the user know their site is ready and welcome any customization requests",
                        personalize=True,
                    )
            else:
                await WebsiteBuilderService.reply(
                    session,
                    "Your website is ready! Tell me if you'd like to adjust the colors, sections, images, or text.",
                    user_message=message,
                    step_key="generated_ready",
                    step_goal="Let the user know their site is ready and invite edits",
                    personalize=True,
                )

        await WebsiteBuilderService.save_session(session)

        return type("Result", (), {
            "message": session.messages[-1]["content"],
            "quick_actions": session.messages[-1].get("options", []),
            "session": session
        })

    @staticmethod
    async def reply(
        session,
        message,
        options=None,
        data=None,
        *,
        step_key: str = "general",
        step_goal: str = "",
        user_message: str = "",
        personalize: bool = False,
    ):
        lang = getattr(session, "language", None) or "en"
        final_msg = message
        if not user_message:
            user_turns = [m.get("content", "") for m in (getattr(session, "messages", []) or []) if m.get("role") == "user"]
            if user_turns:
                user_message = str(user_turns[-1])

        if user_message or personalize:
            final_msg = await WebsiteChatAssistant.craft_reply(
                session=session,
                user_message=user_message,
                base_reply=message,
                step_key=step_key,
                step_goal=step_goal or f"Respond politely in {lang} conveying: {message}",
                lang=lang,
                use_llm=personalize,
            )

        WebsiteBuilderService.add_ai_message(
            session,
            final_msg,
            options=options,
            data=data
        )

    # ---------------------------------------------------------
    # CONFIRMATION SUMMARY HELPER
    # ---------------------------------------------------------

    @staticmethod
    async def show_confirmation_summary(session):
        lang = getattr(session, "language", "en")
        name = session.collected_data.get("Business Name", "Your Business")
        cat = session.collected_data.get("Business Category", "Business")
        offerings = session.collected_data.get("Products/Services", "Catalog & Services")
        design = session.collected_data.get("selected_template_name", "Modern Showcase")
        has_logo = bool(session.collected_data.get("Logo"))
        logo_status = session.collected_data.get("logo_status")
        if logo_status == "uploaded":
            logo_info = "Uploaded Custom Logo" if lang == "en" else "Aapka Uploaded Logo" if lang == "hinglish" else "अपलोड किया गया लोगो"
        elif has_logo or logo_status in ["generated", "available"]:
            logo_info = f"AI Generated ({cat})" if lang == "en" else f"AI Generated Logo ({cat})" if lang == "hinglish" else f"AI द्वारा तैयार लोगो ({cat})"
        else:
            logo_info = "AI Custom Monogram"

        summary = WebsiteBuilderService.get_localized_text(
            "summary",
            lang,
            name=name,
            category=cat,
            offerings=offerings,
            design=design,
            logo_info=logo_info
        )

        if lang == "hinglish":
            options = [
                {"label": "🚀 Website Bana Do", "action": "generate"},
                {"label": "📝 Details Add Karein", "action": "add_page_content"},
                {"label": "Details Badlein", "action": "edit_details"}
            ]
        elif lang == "hi":
            options = [
                {"label": "🚀 वेबसाइट बनाएं", "action": "generate"},
                {"label": "📝 पेज विवरण जोड़ें", "action": "add_page_content"},
                {"label": "विवरण बदलें", "action": "edit_details"}
            ]
        else:
            options = [
                {"label": "🚀 Build the Website", "action": "generate"},
                {"label": "📝 Add Specific Page Details", "action": "add_page_content"},
                {"label": "Edit Details", "action": "edit_details"}
            ]

        await WebsiteBuilderService.reply(session, summary, options=options)

    # ---------------------------------------------------------
    # INDUSTRY QUESTIONS
    # ---------------------------------------------------------

    @staticmethod
    async def ask_industry_question(session):
        category = session.collected_data.get("Business Category", "").lower()
        lang = getattr(session, "language", "en")

        questions = {
            "servers & cloud hosting": {
                "en": "What server solutions do you specialize in? For example, dedicated bare-metal, VPS, cloud instances, DDoS protection, or 24/7 managed support?",
                "hinglish": "Aapki main server services kya hain? Jaise dedicated servers, cloud VPS, web hosting, DDoS protection ya 24/7 server management?",
                "hi": "आप मुख्य रूप से किस प्रकार के सर्वर प्रदान करते हैं? जैसे डेडिकेटेड सर्वर, क्लाउड वीपीएस या वेब होस्टिंग?"
            },
            "farm house & resort": {
                "en": "What amenities or experiences do you offer? For example, swimming pool, weekend stays, organic farming, or private party bookings?",
                "hinglish": "Aapke farm house par kya suvidhayein hain? Jaise pool, weekend stay, organic food ya party booking?",
                "hi": "आपके फार्म हाउस में क्या सुविधाएं हैं? जैसे स्विमिंग पूल, वीकेंड स्टे, पार्टी बुकिंग आदि?"
            },
            "stationery & books": {
                "en": "What are your popular products? For example, school & office supplies, art materials, book collections, or printing services?",
                "hinglish": "Aapke paas main products kya hain? Jaise school/office stationery, art craft supplies, books ya printing?",
                "hi": "आपके मुख्य उत्पाद क्या हैं? जैसे स्कूल व ऑफिस स्टेशनरी, किताबें या प्रिंटिंग सेवाएँ?"
            },
            "korean sweet shop": {
                "en": "What signature Korean treats do you serve? For example, Bingsu, traditional hangwa, mochi, or Korean specialty beverages?",
                "hinglish": "Aapke yahan konsi Korean sweets special hain? Jaise Bingsu, Mochi, Korean desserts ya bubble tea?",
                "hi": "आपकी दुकान की क्या विशेषता है? जैसे बिंगसू, मोची या अन्य कोरियन मिठाइयाँ?"
            },
            "indian sweet shop": {
                "en": "What makes your sweet shop special? For example, traditional recipes, pure desi ghee sweets, or festival gift boxes?",
                "hinglish": "Aapki mithai ki dukaan ki kya khaasiyat hai? Jaise pure desi ghee mithai, festival gift hampers ya fresh rasgulla?",
                "hi": "आपकी मिठाई की क्या खासियत है? जैसे शुद्ध देसी घी की मिठाइयाँ, काजू कतली या उपहार बॉक्स?"
            },
            "flower shop": {
                "en": "Do you offer wedding decorations, custom bouquets, express same-day delivery, or plant collections?",
                "hinglish": "Kya aap custom bouquets, shaadi/event decoration ya same-day flower delivery offer karte hain?",
                "hi": "क्या आप फूलों के गुलदस्ते, सजावट या होम डिलीवरी की सेवा देते हैं?"
            },
            "gym & fitness": {
                "en": "What programs do you offer? For example, strength training, personal coaching, cardio, yoga, or weight loss plans?",
                "hinglish": "Aapke gym me kya facilities hain? Jaise strength training, personal trainer, cardio ya yoga?",
                "hi": "आपके जिम में क्या सुविधाएं हैं? जैसे स्ट्रेंथ ट्रेनिंग, पर्सनल ट्रेनर, कार्डियो या योग?"
            },
            "grocery & kirana": {
                "en": "Do you offer daily essentials, fresh fruits & vegetables, or quick home delivery?",
                "hinglish": "Kya aap daily groceries ke sath free home delivery ya fresh produce offer karte hain?",
                "hi": "क्या आप दैनिक किराना सामान और होम डिलीवरी की सुविधा प्रदान करते हैं?"
            },
            "medical & clinic": {
                "en": "What healthcare services do you provide? For example, doctor consultations, dental treatments, or pharmacy?",
                "hinglish": "Aapke clinic me kya healthcare services uplabdh hain? Jaise doctor consultation, lab tests ya pharmacy?",
                "hi": "आपके क्लीनिक में क्या चिकित्सा सेवाएँ उपलब्ध हैं?"
            }
        }

        matched_q = None
        for k, q_dict in questions.items():
            if k in category or category in k:
                matched_q = q_dict.get(lang) or q_dict.get("en")
                break

        if not matched_q:
            matched_q = WebsiteBuilderService.get_localized_text("ask_industry_default", lang)

        await WebsiteBuilderService.reply(session, matched_q)

    # ---------------------------------------------------------
    # BRAND KIT & LOGO VALIDATION
    # ---------------------------------------------------------

    @staticmethod
    async def ask_logo_question(session, user_id=None):
        lang = getattr(session, "language", "en")
        b_name = session.collected_data.get("Business Name", "Your Business")
        b_cat = session.collected_data.get("Business Category", "Business")

        brand = await WebsiteBuilderService.get_saved_brand(user_id or session.user_id, session)
        saved_logo = (brand or {}).get("logo_url")

        session.collected_data["onboarding_step"] = "logo_check"
        session.current_step = 6

        if saved_logo:
            if lang == "hinglish":
                text = f"Aapke Brand Kit me ek logo pehle se saved hai. Kya aap wahi logo use karna chahenge, apna logo upload karna chahenge, ya hum '{b_name}' ke liye naya AI logo generate karein?"
                options = [
                    {"label": "✅ Use Saved Logo", "action": "use_saved_logo"},
                    {"label": "📁 Upload My Logo", "action": "upload_logo"},
                    {"label": "✨ Auto-Generate AI Logo", "action": "generate_logo"},
                    {"label": "🎨 Open Brand Kit", "action": "open_brand_kit"}
                ]
            elif lang == "hi":
                text = f"आपके ब्रांड किट में एक लोगो पहले से मौजूद है। क्या आप वही लोगो उपयोग करना चाहेंगे, नया लोगो अपलोड करना चाहेंगे, या हम '{b_name}' के लिए नया लोगो बनाएं?"
                options = [
                    {"label": "✅ पुराना लोगो उपयोग करें", "action": "use_saved_logo"},
                    {"label": "📁 नया लोगो अपलोड करें", "action": "upload_logo"},
                    {"label": "✨ नया लोगो बनाएं (AI)", "action": "generate_logo"},
                    {"label": "🎨 ब्रांड किट खोलें", "action": "open_brand_kit"}
                ]
            else:
                text = f"We found a saved logo in your Brand Kit. Would you like to use your saved logo, upload your own, or auto-generate a custom logo for '{b_name}'?"
                options = [
                    {"label": "✅ Use Saved Logo", "action": "use_saved_logo"},
                    {"label": "📁 Upload My Logo", "action": "upload_logo"},
                    {"label": "✨ Auto-Generate AI Logo", "action": "generate_logo"},
                    {"label": "🎨 Open Brand Kit", "action": "open_brand_kit"}
                ]
        else:
            if lang == "hinglish":
                text = f"Kya aapke paas '{b_name}' ka logo pehle se hai, ya hum aapke business ke hisab se ek naya AI logo generate kar dein?"
                options = [
                    {"label": "📁 Mere Paas Logo Hai (Upload)", "action": "upload_logo"},
                    {"label": "✨ Naya AI Logo Generate Karein", "action": "generate_logo"},
                    {"label": "⚡ Monogram Logo se Banao", "action": "monogram_logo"},
                    {"label": "🎨 Brand Kit me banayein", "action": "open_brand_kit"}
                ]
            elif lang == "hi":
                text = f"क्या आपके पास '{b_name}' का लोगो पहले से है, या हम आपके व्यवसाय के लिए एक नया आकर्षक लोगो तैयार कर दें?"
                options = [
                    {"label": "📁 मेरे पास लोगो है (अपलोड करें)", "action": "upload_logo"},
                    {"label": "✨ नया लोगो बनाएं (AI)", "action": "generate_logo"},
                    {"label": "⚡ मोनोग्राम लोगो के साथ बनाएं", "action": "monogram_logo"},
                    {"label": "🎨 ब्रांड किट में बनाएं", "action": "open_brand_kit"}
                ]
            else:
                text = f"Do you already have a logo for '{b_name}', or would you like me to generate a custom logo for your business?"
                options = [
                    {"label": "📁 I Have a Logo (Upload)", "action": "upload_logo"},
                    {"label": "✨ Auto-Generate AI Logo", "action": "generate_logo"},
                    {"label": "⚡ Continue with Monogram", "action": "monogram_logo"},
                    {"label": "🎨 Create in Brand Kit", "action": "open_brand_kit"}
                ]

        await WebsiteBuilderService.reply(session, text, options=options)

    @staticmethod
    async def check_logo_and_continue(user_id, session, action=None, message=""):
        logo = session.collected_data.get("Logo")
        if not logo:
            await WebsiteBuilderService.ask_logo_question(session, user_id=user_id)
            return

        session.collected_data["onboarding_step"] = "confirmation"
        session.current_step = 7
        await WebsiteBuilderService.show_confirmation_summary(session)

    # ---------------------------------------------------------
    # TEMPLATE RECOMMENDATIONS
    # ---------------------------------------------------------

    @staticmethod
    async def generate_recommendations(session):
        category = session.collected_data.get("Business Category", "Business")
        lang = getattr(session, "language", "en")

        templates_by_category = {
            "Servers & Cloud Hosting": [
                ("CloudForge Enterprise", "High-performance data center & cloud server hosting layout with uptime guarantees."),
                ("HostMatrix Infrastructure", "Clean, modern server solutions with dedicated hardware showcase and pricing plans."),
                ("Apex Cloud Network", "Sleek tech infrastructure layout highlighting VPS, scalability, and 24/7 technical support.")
            ],
            "Farm House & Resort": [
                ("Nature Retreat", "Rustic luxury design with scenic farm views and booking options."),
                ("Green Meadows", "Peaceful countryside layout highlighting outdoor amenities and stays."),
                ("Heritage Farm Stay", "Warm earthy aesthetic celebrating nature, pool, and organic food.")
            ],
            "Stationery & Books": [
                ("Page & Pen", "Organized vibrant storefront for stationery, art supplies, and gifts."),
                ("Scholar's Haven", "Clean minimalist layout highlighting publications and essentials."),
                ("Creative Corner", "Modern colorful showcase for artisan papercrafts and school supplies.")
            ],
            "Korean Sweet Shop": [
                ("K-Sweet Delight", "Trendy pastel aesthetic featuring bingsu, mochi, and specialty desserts."),
                ("Seoul Treats", "Modern minimalist Asian confectionery storefront."),
                ("Blossom Cafe", "Chic cafe and sweet shop layout with vibrant dessert photo highlights.")
            ],
            "Indian Sweet Shop": [
                ("Royal Mithai", "Traditional Indian sweets with a premium royal design."),
                ("Sweet Heritage", "Warm traditional design with rich product galleries."),
                ("Modern Mithai", "Clean modern storefront for Indian sweets and hampers.")
            ],
            "Flower Shop": [
                ("Floral Elegance", "Elegant floral photography and soft romantic colors."),
                ("Bloom & Blossom", "Modern bouquet-focused storefront with delivery highlights."),
                ("Botanical Garden", "Natural botanical layout with green accents and plant collections.")
            ],
            "Gym & Fitness": [
                ("Iron Forge Fitness", "Bold fitness-focused design with workout program highlights."),
                ("Pulse Athletics", "Modern athletic website with strong membership CTAs."),
                ("Zenith Wellness", "Premium wellness, yoga, and fitness layout.")
            ],
            "Restaurant & Cafe": [
                ("Culinary Premium", "Elegant dining presentation with signature menu showcases."),
                ("Modern Bistro", "Modern food-focused layout with table booking options."),
                ("Taste & Tradition", "Warm hospitality design highlighting authentic flavors.")
            ],
            "Clothing & Fashion": [
                ("Style Avenue", "Premium fashion storefront with lookbook and collections."),
                ("Minimal Wardrobe", "Minimal product-led layout for modern apparel."),
                ("Urban Collection", "Bold contemporary fashion design.")
            ],
            "Grocery & Kirana": [
                ("Daily Fresh Mart", "Organized essentials catalog with express pickup and local delivery."),
                ("Green Pantry", "Fresh farm produce and daily grocery showcase."),
                ("Quick Kirana", "Vibrant community storefront with daily deals.")
            ],
            "Medical & Clinic": [
                ("HealthFirst Care", "Clean, trustworthy medical presentation with appointment booking."),
                ("Vitality Wellness", "Modern healthcare and clinic layout with doctor profiles."),
                ("Apex Dental & Care", "Professional healthcare showcase with service breakdown.")
            ]
        }

        selected = None
        for cat_key, t_list in templates_by_category.items():
            if cat_key.lower() in category.lower() or category.lower() in cat_key.lower():
                selected = t_list
                break

        if not selected:
            clean_cat = category.strip() or "Business"
            selected = [
                (f"{clean_cat} Premier", f"Modern professional layout designed specifically for {clean_cat}."),
                (f"{clean_cat} Showcase", f"Vibrant showcase highlighting your signature {clean_cat} offerings."),
                (f"{clean_cat} Classic", f"Clean, elegant storefront presenting your services and brand story.")
            ]

        recommendations = []
        for index, (name, description) in enumerate(selected):
            rec_id = f"{category.lower().replace(' ', '-')}-{index + 1}"
            recommendations.append({
                "id": rec_id,
                "templateId": rec_id,
                "templateName": name,
                "name": name,
                "label": name,
                "action": "select_template",
                "description": description,
                "reason": f"Designed for {category}",
                "style": name
            })

        session.recommendations = recommendations
        session.collected_data["onboarding_step"] = "template_selection"
        session.current_step = 4

        intro_text = WebsiteBuilderService.get_localized_text("templates_intro", lang, category=category)
        await WebsiteBuilderService.reply(session, intro_text, options=recommendations)
        await WebsiteBuilderService.save_session(session)

        return type("Result", (), {
            "message": session.messages[-1]["content"],
            "quick_actions": recommendations,
            "session": session
        })

    # ---------------------------------------------------------
    # WEBSITE GENERATION
    # ---------------------------------------------------------

    @staticmethod
    def _create_fallback_website(
        business_name: str,
        category: str,
        theme: dict,
        logo: str,
        service_tab_name: str,
        offerings: str = "",
        details: str = "",
        lang: str = "en",
    ) -> dict:
        from app.services.website_design_system import get_language_pack
        lp = get_language_pack(lang)
        nav = [lp["home"], lp["about"], service_tab_name, lp["contact"]]
        stats_sec = WebsiteBuilderService.get_default_stats_section(category)
        test_sec = WebsiteBuilderService.get_default_testimonials_section(business_name, category)
        faq_sec = WebsiteBuilderService.get_default_faq_section(business_name, category)
        cta_sec = WebsiteBuilderService.get_default_cta_section(business_name, category)
        if lang != "en":
            test_sec["title"] = lp["testimonials_title"]
            faq_sec["title"] = lp["faq_title"]
            cta_sec["cta"] = lp["cta_btn"]

        hero_img = WebsiteBuilderService.resolve_curated_image(category, f"{business_name} {category} storefront", 0, True)
        about_img = WebsiteBuilderService.resolve_curated_image(category, f"{business_name} craftsmanship", 1, False)

        pages = [
            {
                "name": lp["home"],
                "sections": [
                    {"type": "navbar", "title": business_name, "logo": logo, "navigation": nav},
                    {
                        "type": "hero",
                        "title": business_name if lang != "en" else f"Welcome to {business_name}",
                        "subtitle": (details or offerings or f"{category} — {business_name}"),
                        "cta": lp["explore"],
                        "secondary_cta": lp["about_cta"],
                        "image_url": hero_img,
                        "image_prompt": f"Professional photography of {category}"
                    },
                    stats_sec,
                    {
                        "type": "features",
                        "title": lp["why_choose"],
                        "subtitle": f"{business_name} — {category}",
                        "items": [
                            {"title": "Premium Quality", "description": f"{business_name} {category}", "image_url": WebsiteBuilderService.resolve_curated_image(category, "quality", 2, False)},
                            {"title": "Customer First", "description": offerings or category, "image_url": WebsiteBuilderService.resolve_curated_image(category, "service", 3, False)},
                            {"title": "Trusted Craft", "description": details or category, "image_url": WebsiteBuilderService.resolve_curated_image(category, "trust", 4, False)}
                        ]
                    },
                    {
                        "type": "about",
                        "title": f"{lp['about']}: {business_name}",
                        "subtitle": category,
                        "description": f"{business_name} — {category}. {details or offerings or ''}".strip(),
                        "image_url": about_img
                    },
                    test_sec,
                    faq_sec,
                    cta_sec,
                    {"type": "footer", "title": business_name, "logo": logo}
                ]
            },
            {
                "name": lp["about"],
                "sections": [
                    {"type": "navbar", "title": business_name, "logo": logo, "navigation": nav},
                    {
                        "type": "about",
                        "title": f"{lp['about']} — {business_name}",
                        "subtitle": category,
                        "description": f"{business_name} — {category}. {details or offerings or ''}".strip(),
                        "image_url": about_img
                    },
                    {"type": "footer", "title": business_name, "logo": logo}
                ]
            },
            {
                "name": service_tab_name,
                "sections": [
                    {"type": "navbar", "title": business_name, "logo": logo, "navigation": nav},
                    {
                        "type": "products",
                        "title": service_tab_name,
                        "subtitle": f"{business_name} — {category}",
                        "items": [
                            {"title": f"{category} #1", "description": offerings or category, "price": "Contact", "image_url": WebsiteBuilderService.resolve_curated_image(category, "signature", 2, False)},
                            {"title": f"{category} #2", "description": category, "price": "Contact", "image_url": WebsiteBuilderService.resolve_curated_image(category, "custom", 3, False)},
                            {"title": f"{category} #3", "description": category, "price": "Contact", "image_url": WebsiteBuilderService.resolve_curated_image(category, "express", 4, False)}
                        ]
                    },
                    {"type": "footer", "title": business_name, "logo": logo}
                ]
            },
            {
                "name": lp["contact"],
                "sections": [
                    {"type": "navbar", "title": business_name, "logo": logo, "navigation": nav},
                    {
                        "type": "contact",
                        "title": f"{lp['contact']} — {business_name}",
                        "subtitle": f"{business_name} ({category})",
                        "hours": "Mon - Sat: 9:00 AM - 8:00 PM"
                    },
                    {"type": "footer", "title": business_name, "logo": logo}
                ]
            }
        ]

        return {
            "business_name": business_name,
            "business_category": category,
            "logo": logo,
            "theme": theme,
            "navigation": nav,
            "language": lang,
            "pages": pages
        }

    @staticmethod
    async def generate_website(session, user_id=None):
        collected = session.collected_data

        business_name = (
            collected.get("Business Name")
            or collected.get("business_name")
            or collected.get("businessName")
        )
        category = (
            collected.get("Business Category")
            or collected.get("business_category")
            or collected.get("businessCategory")
            or collected.get("category")
        )
        lang = getattr(session, "language", "en") or "en"

        if not (business_name and category):
            try:
                biz = await BusinessService.get_business_by_owner(user_id or session.user_id)
                if biz:
                    business_name = business_name or getattr(biz, "business_name", None)
                    category = category or getattr(biz, "business_category", None)
            except Exception:
                pass

        business_name = (business_name or "My Business").strip()
        category = (category or "Business").strip()
        collected["Business Name"] = business_name
        collected["Business Category"] = category
        category = collected.get("Business Category")
        lang = getattr(session, "language", "en") or "en"

        if not collected.get("Logo"):
            brand = collected.get("Brand Guidelines") or {}
            theme = WebsiteBuilderService.resolve_palette(category=category, brand_guidelines=brand)
            collected["Logo"] = WebsiteBuilderService.generate_dynamic_logo(
                business_name, category, theme["primary"]
            )
            collected["logo_status"] = "available"

        WebsiteBuilderService.add_ai_message(
            session,
            "Creating your website. Preparing your layout, content and images...",
            message_type="generation_status"
        )

        await WebsiteBuilderService.save_session(session)

        brand = collected.get("Brand Guidelines") or {}
        offerings = collected.get("Products/Services", "")
        details = collected.get("industry_details", "")
        custom_story = collected.get("custom_page_content", "")
        sel_template_id = collected.get("selected_template_id") or getattr(session, "selected_template", None)
        sel_template_name = collected.get("selected_template_name") or f"{category} Modern Pro"

        theme = WebsiteBuilderService.resolve_palette(
            text=f"{business_name} {category} {offerings} {details} {custom_story}",
            category=category,
            brand_guidelines=brand,
            template_id=sel_template_id,
            template_name=sel_template_name,
            custom_prompt=f"{offerings} {details} {custom_story}",
        )

        logo = collected["Logo"]

        ai = AIProviderFactory.get_provider(preferred="openai")

        lang_pack = get_language_pack(lang)
        is_retail_cat = any(w in category.lower() for w in ["shop", "store", "flower", "sweet", "boutique", "bakery", "jewel", "mithai", "kirana"])
        service_tab_name = lang_pack["products"] if is_retail_cat else lang_pack["services"]
        navigation_tabs = [lang_pack["home"], lang_pack["about"], service_tab_name, lang_pack["contact"]]
        layout_variant = theme.get("layout_variant", "minimal_studio")

        prompt = f"""
Create a complete, modern, bespoke, multi-page professional website tailored uniquely to this business and design archetype.

BUSINESS NAME: {business_name}
BUSINESS CATEGORY: {category}
PRODUCTS/SERVICES: {offerings or category}
ADDITIONAL DETAILS: {details}
CUSTOM PAGE CONTENT & STORY: {custom_story}
SELECTED TEMPLATE: {sel_template_name}
DESIGN ARCHETYPE: {layout_variant} (primary: {theme['primary']}, font: {theme['font']})
TARGET WEBSITE LANGUAGE: {lang_pack['name']}

MANDATORY LANGUAGE RULE:
{lang_pack['llm_rule']}

REQUIREMENTS:
1. Multi-Page Architecture: Generate 4 distinct pages in the "pages" array with localized tab names matching: {json.dumps(navigation_tabs, ensure_ascii=False)}:
   - Page 1 ("{navigation_tabs[0]}"): Navbar, Hero, Stats (4 authentic metrics), Features (3-4 tailored highlights), About, Testimonials (3 realistic reviews), FAQ (3-4 helpful questions), CTA, Footer.
   - Page 2 ("{navigation_tabs[1]}"): Navbar, About story, Features/Core Values, Footer.
   - Page 3 ("{service_tab_name}"): Navbar, Products/Services (4-6 authentic offerings based on '{offerings or category}' with realistic pricing/details if applicable), Gallery, Footer.
   - Page 4 ("{navigation_tabs[3]}"): Navbar, Contact, Footer.
2. Design & Copy Originality:
   - Tailor section headlines, badges, CTA labels, and layout rhythm uniquely for {business_name} ({category}) using the {layout_variant} aesthetic. Avoid generic clichés.
3. Output strictly valid JSON matching this exact schema (keep JSON keys in English, write all display text values in {lang_pack['name']}):
{{
  "pages": [
    {{
      "name": "{navigation_tabs[0]}",
      "sections": [
        {{"type": "navbar", "title": "{business_name}", "navigation": {json.dumps(navigation_tabs, ensure_ascii=False)}}},
        {{"type": "hero", "title": "Compelling headline in {lang_pack['name']}", "subtitle": "Clear value proposition in {lang_pack['name']}", "cta": "Primary CTA in {lang_pack['name']}", "secondary_cta": "Secondary CTA in {lang_pack['name']}", "image_prompt": "high quality English photo prompt for {category}"}},
        {{"type": "stats", "title": "{lang_pack['why_choose']}", "items": [{{"label": "Metric 1", "value": "100%", "description": "Detail"}}, {{"label": "Metric 2", "value": "10,000+", "description": "Detail"}}, {{"label": "Metric 3", "value": "24/7", "description": "Detail"}}, {{"label": "Metric 4", "value": "4.9★", "description": "Detail"}}]}},
        {{"type": "features", "title": "{lang_pack['why_choose']}", "subtitle": "Key strengths in {lang_pack['name']}", "items": [{{"title": "Feature 1", "description": "Short detail"}}, {{"title": "Feature 2", "description": "Short detail"}}, {{"title": "Feature 3", "description": "Short detail"}}]}},
        {{"type": "about", "title": "About heading in {lang_pack['name']}", "subtitle": "Subtitle", "description": "Authentic 2-3 sentence story in {lang_pack['name']}", "image_prompt": "English photo prompt for {category} team or workspace"}},
        {{"type": "testimonials", "title": "{lang_pack['testimonials_title']}", "items": [{{"name": "Customer 1", "role": "Role", "quote": "Authentic review in {lang_pack['name']}"}}, {{"name": "Customer 2", "role": "Role", "quote": "Authentic review in {lang_pack['name']}"}}, {{"name": "Customer 3", "role": "Role", "quote": "Authentic review in {lang_pack['name']}"}}]}},
        {{"type": "faq", "title": "{lang_pack['faq_title']}", "items": [{{"question": "Question 1 in {lang_pack['name']}", "answer": "Answer 1"}}, {{"question": "Question 2 in {lang_pack['name']}", "answer": "Answer 2"}}, {{"question": "Question 3 in {lang_pack['name']}", "answer": "Answer 3"}}]}},
        {{"type": "cta", "title": "Compelling CTA title in {lang_pack['name']}", "subtitle": "Short persuasive line", "cta": "{lang_pack['cta_btn']}", "secondary_cta": "{lang_pack['explore']}"}},
        {{"type": "footer", "title": "{business_name}"}}
      ]
    }},
    {{
      "name": "{navigation_tabs[1]}",
      "sections": [
        {{"type": "navbar", "title": "{business_name}"}},
        {{"type": "about", "title": "Mission heading in {lang_pack['name']}", "description": "Company mission and expertise in {lang_pack['name']}"}},
        {{"type": "features", "title": "Core values in {lang_pack['name']}", "items": [{{"title": "Value 1", "description": "Detail"}}, {{"title": "Value 2", "description": "Detail"}}, {{"title": "Value 3", "description": "Detail"}}]}},
        {{"type": "footer", "title": "{business_name}"}}
      ]
    }},
    {{
      "name": "{service_tab_name}",
      "sections": [
        {{"type": "navbar", "title": "{business_name}"}},
        {{"type": "products", "title": "{service_tab_name}", "items": [{{"title": "Offering 1", "description": "Detail", "price": "Price if known", "image_prompt": "English photo prompt for offering 1"}}, {{"title": "Offering 2", "description": "Detail", "image_prompt": "English photo prompt for offering 2"}}, {{"title": "Offering 3", "description": "Detail", "image_prompt": "English photo prompt for offering 3"}}, {{"title": "Offering 4", "description": "Detail", "image_prompt": "English photo prompt for offering 4"}}]}},
        {{"type": "footer", "title": "{business_name}"}}
      ]
    }},
    {{
      "name": "{navigation_tabs[3]}",
      "sections": [
        {{"type": "navbar", "title": "{business_name}"}},
        {{"type": "contact", "title": "{navigation_tabs[3]}", "subtitle": "Contact invite in {lang_pack['name']}", "hours": "Mon - Sat: 9:00 AM - 8:00 PM"}},
        {{"type": "footer", "title": "{business_name}"}}
      ]
    }}
  ]
}}
"""

        try:
            result = await asyncio.wait_for(
                ai.generate_json(
                    prompt,
                    system_prompt=(
                        f"You are an elite website designer and multilingual copywriter fluent in {lang_pack['name']}. "
                        f"{lang_pack['llm_rule']} "
                        "Never invent fake phone numbers, addresses, or emails unless provided in ADDITIONAL DETAILS."
                    ),
                    temperature=0.45,
                    max_tokens=4500,
                ),
                timeout=35.0,
            )

        except Exception:
            logger.exception("Website generation failed or timed out; falling back to deterministic template")
            result = WebsiteBuilderService._create_fallback_website(
                business_name=business_name,
                category=category,
                theme=theme,
                logo=logo,
                service_tab_name=service_tab_name,
                offerings=offerings,
                details=details,
                lang=lang,
            )

        has_valid_pages = (
            isinstance(result, dict)
            and isinstance(result.get("pages"), list)
            and len(result["pages"]) > 0
            and any(isinstance(p, dict) and isinstance(p.get("sections"), list) and len(p["sections"]) > 0 for p in result["pages"])
        )
        if not has_valid_pages:
            logger.warning("The AI returned an invalid or empty pages structure; falling back.")
            result = WebsiteBuilderService._create_fallback_website(
                business_name=business_name,
                category=category,
                theme=theme,
                logo=logo,
                service_tab_name=service_tab_name,
                offerings=offerings,
                details=details,
                lang=lang,
            )

        pages = result["pages"]
        # Use actual localized page names if GPT emitted them cleanly, otherwise navigation_tabs
        if len(pages) >= 4:
            navigation_tabs = [p.get("name") or navigation_tabs[i] for i, p in enumerate(pages[:4])]

        home_page = pages[0] if pages else None
        if home_page:
            h_sections = home_page.get("sections", [])
            sec_types = [s.get("type", "").lower() for s in h_sections if isinstance(s, dict)]

            if "stats" not in sec_types:
                stats_sec = WebsiteBuilderService.get_default_stats_section(category)
                hero_idx = next((i for i, s in enumerate(h_sections) if s.get("type") == "hero"), -1)
                if hero_idx != -1:
                    h_sections.insert(hero_idx + 1, stats_sec)
                else:
                    h_sections.insert(1, stats_sec)

            sec_types = [s.get("type", "").lower() for s in h_sections if isinstance(s, dict)]
            if "testimonials" not in sec_types:
                test_sec = WebsiteBuilderService.get_default_testimonials_section(business_name, category)
                if lang != "en":
                    test_sec["title"] = lang_pack["testimonials_title"]
                footer_idx = next((i for i, s in enumerate(h_sections) if s.get("type") == "footer"), len(h_sections))
                h_sections.insert(footer_idx, test_sec)

            sec_types = [s.get("type", "").lower() for s in h_sections if isinstance(s, dict)]
            if "faq" not in sec_types:
                faq_sec = WebsiteBuilderService.get_default_faq_section(business_name, category)
                if lang != "en":
                    faq_sec["title"] = lang_pack["faq_title"]
                footer_idx = next((i for i, s in enumerate(h_sections) if s.get("type") == "footer"), len(h_sections))
                h_sections.insert(footer_idx, faq_sec)

            sec_types = [s.get("type", "").lower() for s in h_sections if isinstance(s, dict)]
            if "cta" not in sec_types:
                cta_sec = WebsiteBuilderService.get_default_cta_section(business_name, category)
                if lang != "en":
                    cta_sec["cta"] = lang_pack["cta_btn"]
                footer_idx = next((i for i, s in enumerate(h_sections) if s.get("type") == "footer"), len(h_sections))
                h_sections.insert(footer_idx, cta_sec)

        for page in pages:
            for section_index, section in enumerate(page.get("sections", [])):
                if not isinstance(section, dict):
                    continue

                section_type = section.get("type", "")

                if section_type == "navbar":
                    section["logo"] = logo
                    section["title"] = business_name
                    section["navigation"] = navigation_tabs

                if section_type == "footer":
                    section["logo"] = logo
                    section["title"] = business_name

                if section_type == "hero":
                    section["image_url"] = (
                        WebsiteBuilderService.resolve_curated_image(
                            category,
                            section.get("image_prompt", category),
                            section_index,
                            True
                        )
                    )

                if section_type in ["about", "story"]:
                    section["image_url"] = (
                        WebsiteBuilderService.resolve_curated_image(
                            category,
                            section.get("image_prompt", f"about {category}"),
                            section_index + 1,
                            False
                        )
                    )

                for item_index, item in enumerate(section.get("items", [])):
                    if isinstance(item, dict):
                        item_prompt = item.get("image_prompt") or item.get("title") or category
                        item["image_url"] = (
                            WebsiteBuilderService.resolve_curated_image(
                                category,
                                item_prompt,
                                item_index + 2,
                                False
                            )
                        )

        result["business_name"] = business_name
        result["business_category"] = category
        result["logo"] = logo
        result["theme"] = theme
        result["navigation"] = navigation_tabs
        result["language"] = lang
        result["template_id"] = str(sel_template_id or "default")
        result["template_name"] = sel_template_name

        project = WebsiteProject(
            user_id=session.user_id,
            business_id=collected.get("business_id"),
            business_name=business_name,
            session_id=str(session.id),
            template_id=str(session.selected_template or "default"),
            language=session.language or "English",
            pages=pages,
            theme=theme,
            status="draft",
            website_data=result
        )

        collection = await WebsiteBuilderService.get_project_collection()

        doc = project.model_dump(
            by_alias=True,
            exclude={"id"}
        )

        doc["logo"] = logo

        inserted = await collection.insert_one(doc)

        project.id = str(inserted.inserted_id)

        session.website_project_id = project.id
        session.current_step = 8

        collected["onboarding_step"] = "generated"

        style_options = [
            {"label": "🎨 Change Theme Color", "action": "open_theme_modal", "tab": "colors"},
            {"label": "🔤 Change Font Theme", "action": "open_theme_modal", "tab": "fonts"},
            {"label": "🔘 Change Button Colors", "action": "open_theme_modal", "tab": "buttons"}
        ]

        # Replace temporary "Creating your website..." status bubble with final completion reply
        session.messages = [
            m for m in (session.messages or [])
            if m.get("type") != "generation_status"
        ]

        await WebsiteBuilderService.reply(
            session,
            (
                f"Your website for {business_name} has been generated! "
                "You can now preview and edit it below, or customize your theme color, font, and button styling."
            ) if lang == "en" else (
                f"Aapki dukaan '{business_name}' ki website generate ho chuki hai! "
                "Aap live preview dekh sakte hain, ya theme color, font, aur button colors badal sakte hain."
            ) if lang == "hinglish" else (
                f"आपकी दुकान '{business_name}' की वेबसाइट तैयार हो चुकी है! "
                "आप लाइव प्रिव्यू देख सकते हैं, या थीम रंग, फ़ॉन्ट, और बटन रंग बदल सकते हैं।"
            ),
            options=style_options,
            data={
                "siteId": project.id,
                "generatedSiteData": result
            }
        )

        await WebsiteBuilderService.save_session(session)

        return type("Result", (), {
            "message": "Website generated successfully.",
            "quick_actions": style_options,
            "session": session,
            "site_id": project.id,
            "generated_site_data": doc
        })

    # ---------------------------------------------------------
    # WEBSITE REVISION
    # ---------------------------------------------------------

    @staticmethod
    async def revise_website(
        project_id: str,
        user_id: str,
        instructions: str
    ):
        site = await WebsiteBuilderService.get_website(project_id, user_id)

        if not site:
            raise HTTPException(status_code=404, detail="Website not found")

        ai = AIProviderFactory.get_provider(preferred="openai")

        prompt = f"""
Modify this existing website.

Business: {site.business_name}

Instructions:
{instructions}

Existing pages:
{json.dumps(site.pages, default=str)}

Rules:
- Preserve the business category.
- Preserve all unrelated sections.
- Modify only what the user requests.
- Never introduce unrelated images.
- Never invent business information.
- Return the complete updated pages array as JSON.
"""

        result = await ai.generate_json(
            prompt,
            system_prompt=(
                "You are an expert website editor. "
                "Make minimal and safe changes."
            ),
            temperature=0.2,
            max_tokens=8192
        )

        pages = result.get("pages") if isinstance(result, dict) else None

        if not pages:
            raise HTTPException(
                status_code=502,
                detail="The AI could not produce a valid website revision."
            )

        collection = await WebsiteBuilderService.get_project_collection()

        await collection.update_one(
            {
                "_id": ObjectId(project_id),
                "user_id": user_id
            },
            {
                "$set": {
                    "pages": pages,
                    "website_data.pages": pages,
                    "updated_at": datetime.now(timezone.utc)
                },
                "$inc": {"version": 1}
            }
        )

        site.pages = pages

        return site

    # ---------------------------------------------------------
    # DIRECT EDIT
    # ---------------------------------------------------------

    @staticmethod
    async def apply_website_edit(
        user_id: str,
        session_id: str,
        instruction: str,
        current_state: dict
    ):
        session = await WebsiteBuilderService.get_session(session_id, user_id)

        if not session:
            return {
                "action": "error",
                "message": "Website session not found."
            }

        category = session.collected_data.get("Business Category", "")

        b_name = session.collected_data.get('Business Name') or current_state.get('business_name', 'Business')

        resolved_category = (
            WebsiteBuilderService.detect_business_category(b_name + " " + instruction)
            or WebsiteBuilderService.detect_business_category(b_name)
        )
        if resolved_category and (category in ["Hii", "Hi", "Hello", "Hey", "", None] or resolved_category in ["Medical & Clinic", "Farm House & Resort", "Stationery & Books"]):
            category = resolved_category
            session.collected_data["Business Category"] = category
            if session.website_project_id:
                p_coll = await WebsiteBuilderService.get_project_collection()
                await p_coll.update_one(
                    {"_id": ObjectId(session.website_project_id), "user_id": user_id},
                    {"$set": {"business_category": category, "website_data.business_category": category}}
                )

        lang = WebsiteBuilderService.detect_language_mode(instruction, getattr(session, "language", "en"))
        session.language = lang

        # Handle friendly conversational questions / greetings / thanks during post-gen chat
        # without trying to mutate the website JSON unnecessarily.
        lower_category = (category or "").lower()
        lower_instruction = instruction.lower()
        edit_action_keywords = (
            "color", "colour", "rang", "font", "button", "btn", "logo", "image", "photo",
            "section", "page", "text", "headline", "title", "add", "remove", "delete",
            "change", "update", "edit", "replace", "badal", "badlo", "hatao", "jodo",
            "dark", "light", "theme", "footer", "header", "navbar", "hero", "faq",
            "testimonial", "review", "contact", "phone", "address", "email", "price",
        )
        conv_kind = WebsiteChatAssistant.classify_conversational_intent(instruction, "generated", session.collected_data)
        if conv_kind and not any(k in lower_instruction for k in edit_action_keywords):
            WebsiteBuilderService.add_user_message(session, instruction)
            friendly_chat = await WebsiteChatAssistant.answer_conversational(
                session=session,
                user_message=instruction,
                conv_kind=conv_kind,
                step="generated",
                sub_step="category",
                lang=lang,
            )
            WebsiteBuilderService.add_ai_message(session, friendly_chat)
            await WebsiteBuilderService.save_session(session)
            return {
                "action": "chat_reply",
                "message": friendly_chat,
                "updated_state": current_state,
            }

        is_logo_request = any(w in lower_instruction for w in ["logo", "लोगो", "monogram", "brand mark", "icon"])
        new_logo = None

        if is_logo_request:
            brand = session.collected_data.get("Brand Guidelines") or {}
            theme = WebsiteBuilderService.resolve_palette(category=category, brand_guidelines=brand)
            new_logo = WebsiteBuilderService.generate_dynamic_logo(b_name, category, theme["primary"])
            session.collected_data["Logo"] = new_logo
            session.collected_data["logo_status"] = "available"
            current_state["logo"] = new_logo

        logo = new_logo or session.collected_data.get('Logo') or current_state.get('logo', '')

        is_button_edit = any(w in lower_instruction for w in ["button", "btn", "बटन", "cta", "button color", "button style"])
        is_font_edit = any(w in lower_instruction for w in ["font", "typeface", "typography", "text style", "फ़ॉन्ट", "फॉन्ट"])
        is_theme_color_edit = any(w in lower_instruction for w in [
            "theme color", "palette", "background", "rang", "रंग", "theme ka color",
            "website color", "primary color", "update colors", "change color", "change colors",
            "colors", "color change", "color badal", "color badlo", "rang badlo"
        ])

        COLOR_MAP = {
            "emerald": ("#059669", "#047857"),
            "green": ("#059669", "#047857"),
            "हरा": ("#059669", "#047857"),
            "blue": ("#0284C7", "#0369A1"),
            "ocean": ("#0284C7", "#0369A1"),
            "नीला": ("#0284C7", "#0369A1"),
            "indigo": ("#4F46E5", "#4338CA"),
            "navy": ("#1E40AF", "#1E3A8A"),
            "red": ("#DC2626", "#B91C1C"),
            "crimson": ("#E11D48", "#BE123C"),
            "rose": ("#E11D48", "#BE123C"),
            "लाल": ("#DC2626", "#B91C1C"),
            "orange": ("#EA580C", "#C2410C"),
            "sunset": ("#EA580C", "#C2410C"),
            "coral": ("#F97316", "#EA580C"),
            "संतरी": ("#EA580C", "#C2410C"),
            "नारंगी": ("#EA580C", "#C2410C"),
            "amber": ("#D97706", "#B45309"),
            "gold": ("#D97706", "#B45309"),
            "yellow": ("#EAB308", "#CA8A04"),
            "पीला": ("#D97706", "#B45309"),
            "purple": ("#7C3AED", "#6D28D9"),
            "violet": ("#7C3AED", "#6D28D9"),
            "बैंगनी": ("#7C3AED", "#6D28D9"),
            "pink": ("#EC4899", "#DB2777"),
            "गुलाबी": ("#EC4899", "#DB2777"),
            "teal": ("#0D9488", "#0F766E"),
            "cyan": ("#06B6D4", "#0891B2"),
            "black": ("#18181B", "#09090B"),
            "dark": ("#18181B", "#09090B"),
            "काला": ("#18181B", "#09090B"),
            "slate": ("#1E293B", "#0F172A")
        }

        FONT_MAP = {
            "poppins": "Poppins",
            "inter": "Inter",
            "outfit": "Outfit",
            "playfair display": "Playfair Display",
            "playfair": "Playfair Display",
            "montserrat": "Montserrat",
            "roboto": "Roboto",
            "plus jakarta sans": "Plus Jakarta Sans",
            "plus jakarta": "Plus Jakarta Sans",
            "jakarta": "Plus Jakarta Sans",
            "cinzel": "Cinzel",
            "lato": "Lato",
            "serif": "Playfair Display",
            "sans": "Inter"
        }

        theme_modified = False
        style_desc = []
        if "theme" not in current_state or not isinstance(current_state["theme"], dict):
            current_state["theme"] = {}
        target_theme = current_state["theme"]

        if is_font_edit:
            matched_font = None
            for fk, fval in FONT_MAP.items():
                if fk in lower_instruction:
                    matched_font = fval
                    break
            if matched_font:
                target_theme["font"] = matched_font
                target_theme["font_family"] = matched_font
                theme_modified = True
                style_desc.append(f"font theme '{matched_font}'")

        if is_button_edit:
            btn_hex = re.search(r"#(?:[0-9a-fA-F]{3}){1,2}\b", instruction)
            if btn_hex:
                target_theme["button_color"] = btn_hex.group(0)
                theme_modified = True
                style_desc.append(f"button color {btn_hex.group(0)}")
            else:
                for ck, (prim, _) in COLOR_MAP.items():
                    if ck in lower_instruction:
                        target_theme["button_color"] = prim
                        theme_modified = True
                        style_desc.append(f"button color {ck}")
                        break

            if any(w in lower_instruction for w in ["white text", "text white", "safed text"]):
                target_theme["button_text_color"] = "#ffffff"
                theme_modified = True
            elif any(w in lower_instruction for w in ["dark text", "black text", "text dark", "text black"]):
                target_theme["button_text_color"] = "#111827"
                theme_modified = True

            if any(w in lower_instruction for w in ["pill", "capsule", "oval", "rounded-full"]):
                target_theme["button_radius"] = "9999px"
                theme_modified = True
                style_desc.append("pill-shaped buttons")
            elif any(w in lower_instruction for w in ["square", "sharp"]):
                target_theme["button_radius"] = "0px"
                theme_modified = True
                style_desc.append("square buttons")
            elif any(w in lower_instruction for w in ["rounded", "soft"]):
                target_theme["button_radius"] = "12px"
                theme_modified = True

        if (is_theme_color_edit or any(ck in lower_instruction for ck in COLOR_MAP.keys())) and not is_button_edit:
            col_hex = re.search(r"#(?:[0-9a-fA-F]{3}){1,2}\b", instruction)
            if col_hex:
                target_theme["primary"] = col_hex.group(0)
                target_theme["secondary"] = col_hex.group(0)
                theme_modified = True
                style_desc.append(f"theme color {col_hex.group(0)}")
            else:
                for ck, (prim, sec) in COLOR_MAP.items():
                    if ck in lower_instruction:
                        target_theme["primary"] = prim
                        target_theme["secondary"] = sec
                        if not target_theme.get("button_color"):
                            target_theme["button_color"] = prim
                        theme_modified = True
                        style_desc.append(f"theme color {ck}")
                        break

            if not theme_modified and not is_font_edit:
                ask_msg = (
                    "Which color would you like for your website? You can choose one of the options below or specify any color:"
                    if lang == "en" else
                    "Aap apni website ke liye kaun sa color chahenge? Aap neeche diye gaye options me se chun sakte hain ya koi bhi color bata sakte hain:"
                    if lang == "hinglish" else
                    "आप अपनी वेबसाइट के लिए कौन सा रंग चुनना चाहेंगे? आप नीचे दिए गए विकल्पों में से चुन सकते हैं या कोई रंग बता सकते हैं:"
                )
                color_options = [
                    {"label": "🔵 Sapphire Blue", "action": "set_theme_color", "color": "#0284C7", "name": "Sapphire Blue"},
                    {"label": "🟣 Royal Purple", "action": "set_theme_color", "color": "#7C3AED", "name": "Royal Purple"},
                    {"label": "🟠 Sunset Orange", "action": "set_theme_color", "color": "#EA580C", "name": "Sunset Orange"},
                    {"label": "🔴 Crimson Red", "action": "set_theme_color", "color": "#DC2626", "name": "Crimson Red"},
                    {"label": "🟢 Emerald Green", "action": "set_theme_color", "color": "#059669", "name": "Emerald Green"},
                    {"label": "⚫ Minimal Dark", "action": "set_theme_color", "color": "#18181B", "name": "Minimal Dark"},
                    {"label": "🎨 Custom Color Picker", "action": "open_theme_modal", "tab": "colors"}
                ]
                return {
                    "action": "ask_color",
                    "message": ask_msg,
                    "options": color_options,
                    "updated_state": current_state
                }

        has_uploaded_logo = (
            session.collected_data.get("logo_status") == "uploaded"
            or (
                isinstance(current_state.get("logo"), str)
                and current_state["logo"].startswith("data:image/")
                and not current_state["logo"].startswith("data:image/svg+xml")
            )
        )
        if target_theme.get("primary") and theme_modified and not has_uploaded_logo:
            new_theme_logo = WebsiteBuilderService.generate_dynamic_logo(b_name, category, target_theme["primary"])
            current_state["logo"] = new_theme_logo
            session.collected_data["Logo"] = new_theme_logo
            if current_state.get("pages"):
                for p in current_state["pages"]:
                    for s in p.get("sections", []):
                        if s.get("type") in ["navbar", "footer"]:
                            s["logo"] = new_theme_logo

        is_pure_style_request = (theme_modified or is_logo_request) and not any(
            w in lower_instruction for w in ["add page", "remove", "delete", "write", "change text", "rename", "new section"]
        )

        if is_pure_style_request:
            desc_str = ", ".join(style_desc) if style_desc else "theme styling"
            if lang == "hi":
                base_resp = f"मैंने आपकी वेबसाइट के {desc_str} को अपडेट कर दिया है! लाइव प्रिव्यू में नया स्टाइल तुरंत लागू हो गया है।"
            elif lang == "hinglish":
                base_resp = f"Maine aapki website ka {desc_str} update kar diya hai! Naya styling live preview me update ho chuka hai."
            else:
                base_resp = f"I have updated the {desc_str} for your website! The live preview has been updated with your new styling."

            WebsiteBuilderService.add_user_message(session, instruction)
            resp_text = await WebsiteChatAssistant.craft_reply(
                session=session,
                user_message=instruction,
                base_reply=base_resp,
                step_key="post_gen_style_edit",
                step_goal=f"Warmly confirm updating {desc_str} on their website; if they repeated the exact same edit, offer a fresh phrasing and suggest another complementary polish idea",
                lang=lang,
                use_llm=True,
            )
            WebsiteBuilderService.add_ai_message(session, resp_text)
            await WebsiteBuilderService.save_session(session)

            if session.website_project_id:
                p_coll = await WebsiteBuilderService.get_project_collection()
                await p_coll.update_one(
                    {"_id": ObjectId(session.website_project_id), "user_id": user_id},
                    {
                        "$set": {
                            "theme": target_theme,
                            "website_data.theme": target_theme,
                            "logo": current_state.get("logo"),
                            "website_data.logo": current_state.get("logo"),
                            "updated_at": datetime.now(timezone.utc)
                        },
                        "$inc": {"version": 1}
                    }
                )

            return {
                "action": "update_theme",
                "message": resp_text,
                "updated_state": current_state
            }

        is_content_expand_request = any(
            w in lower_instruction for w in [
                "more content", "add content", "homepage content", "content on homepage",
                "aur content", "zyada content", "content add", "expand content", "richer homepage",
                "content on home", "more section", "more sections"
            ]
        )

        if is_content_expand_request and current_state.get("pages"):
            home_p = next((p for p in current_state["pages"] if p.get("name", "").lower() == "home"), None)
            if home_p:
                h_secs = home_p.get("sections", [])
                sec_types = [s.get("type", "").lower() for s in h_secs if isinstance(s, dict)]

                if "stats" not in sec_types:
                    stats_sec = WebsiteBuilderService.get_default_stats_section(category)
                    hero_idx = next((i for i, s in enumerate(h_secs) if s.get("type") == "hero"), -1)
                    if hero_idx != -1:
                        h_secs.insert(hero_idx + 1, stats_sec)
                    else:
                        h_secs.insert(1, stats_sec)

                sec_types = [s.get("type", "").lower() for s in h_secs if isinstance(s, dict)]
                if "testimonials" not in sec_types:
                    test_sec = WebsiteBuilderService.get_default_testimonials_section(b_name, category)
                    footer_idx = next((i for i, s in enumerate(h_secs) if s.get("type") == "footer"), len(h_secs))
                    h_secs.insert(footer_idx, test_sec)

                sec_types = [s.get("type", "").lower() for s in h_secs if isinstance(s, dict)]
                if "faq" not in sec_types:
                    faq_sec = WebsiteBuilderService.get_default_faq_section(b_name, category)
                    footer_idx = next((i for i, s in enumerate(h_secs) if s.get("type") == "footer"), len(h_secs))
                    h_secs.insert(footer_idx, faq_sec)

                sec_types = [s.get("type", "").lower() for s in h_secs if isinstance(s, dict)]
                if "cta" not in sec_types:
                    cta_sec = WebsiteBuilderService.get_default_cta_section(b_name, category)
                    footer_idx = next((i for i, s in enumerate(h_secs) if s.get("type") == "footer"), len(h_secs))
                    h_secs.insert(footer_idx, cta_sec)

                if lang == "hi":
                    base_resp = f"मैंने {b_name} के होमपेज पर महत्वपूर्ण स्टैट्स, कस्टमर रिव्यू, सामान्य प्रश्न (FAQ) और कॉल-टू-एक्शन बैनर जोड़कर अधिक कंटेंट जोड़ दिया है!"
                elif lang == "hinglish":
                    base_resp = f"Maine {b_name} ke homepage par key stats counters, customer reviews, FAQs aur CTA banner add karke rich content update kar diya hai!"
                else:
                    base_resp = f"I have enriched the Homepage for {b_name} with key business metrics, customer reviews, frequently asked questions, and a high-converting call-to-action banner!"

                WebsiteBuilderService.add_user_message(session, instruction)
                resp_text = await WebsiteChatAssistant.craft_reply(
                    session=session,
                    user_message=instruction,
                    base_reply=base_resp,
                    step_key="post_gen_content_expand",
                    step_goal="Warmly confirm homepage sections were enriched or suggest specific custom sections if they asked again",
                    lang=lang,
                    use_llm=True,
                )
                WebsiteBuilderService.add_ai_message(session, resp_text)
                await WebsiteBuilderService.save_session(session)

                if session.website_project_id:
                    p_coll = await WebsiteBuilderService.get_project_collection()
                    await p_coll.update_one(
                        {"_id": ObjectId(session.website_project_id), "user_id": user_id},
                        {
                            "$set": {
                                "pages": current_state["pages"],
                                "website_data.pages": current_state["pages"],
                                "updated_at": datetime.now(timezone.utc)
                            },
                            "$inc": {"version": 1}
                        }
                    )

                return {
                    "action": "update_text",
                    "message": resp_text,
                    "updated_state": current_state
                }

        category_conflicts = {
            "flower": ["gym", "workout", "fitness equipment"],
            "gym": ["bouquet", "flowers", "floral arrangement"],
            "indian sweet shop": ["gym equipment", "fitness training"]
        }

        for business, conflicting_terms in category_conflicts.items():
            if business in lower_category:
                if any(term in lower_instruction for term in conflicting_terms):
                    return {
                        "action": "clarification_required",
                        "message": (
                            f"Your website is for a {category}. "
                            "This request may conflict with your business category. "
                            "Would you like to change the business theme?"
                        ),
                        "updated_state": current_state
                    }

        ai = AIProviderFactory.get_provider(preferred="openai")

        lang_name = get_language_pack(lang)["name"]

        prompt = f"""
Edit the existing website based on user instruction.

Business category: {category}
Business name: {b_name}
User language: {lang_name}

User instruction:
{instruction}

Current website:
{json.dumps(current_state, default=str)}

Return JSON:
{{
  "action": "update_text",
  "message": "Friendly, conversational response in {lang_name}",
  "updated_state": {{}}
}}

Rules:
- Preserve existing structure and content unless explicitly requested to change.
- Write all updated or added website text strictly in {lang_name} (unless the user asked to switch language).
- If the user asks to change the design/layout/theme style (e.g. dark mode, luxury editorial, organic, vibrant, minimal, bold), set updated_state.theme.layout_variant to one of: "dark_tech", "editorial_luxury", "organic_earth", "vibrant_bistro", "minimal_studio", "bold_commerce" and update colors/font to match.
- In the 'message' field: Speak warmly and naturally to the user in {lang_name}. Keep it to 1-2 friendly, reassuring sentences. NEVER write dry technical changelogs or mention internal codes.
- If requested to modify navbar or tabs:
  - Navbar MUST include the business name "{b_name}" and logo.
  - Navbar tabs MUST include navigation links corresponding to pages (e.g. Home, About, Services/Products, Contact).
- If requested to modify or add hero section or images:
  - Include captivating headline, subtitle, CTAs, and category-matched image prompts.
- If requested to add or modify homepage or content:
  - Ensure the "Home" page is rich, engaging, and comprehensive with:
    1. Hero Section (headline, subtitle, CTAs, badge, category image)
    2. Key Metrics / Stats Bar
    3. Signature Highlights / Features
    4. Brand Story / Why Choose Us Preview
    5. Customer Testimonials
    6. Frequently Asked Questions (FAQ)
    7. Call to Action Banner
- If requested to add or modify pages:
  - Ensure the "pages" array has complete pages (Home, About, Services/Products, Contact) with proper sections.
- Keep all images authentic and relevant to {category}.
"""

        try:
            result = await ai.generate_json(
                prompt,
                system_prompt=(
                    f"You are a helpful, friendly AI website designer. "
                    f"Always respond to the user in {lang_name}. "
                    "Make concise, reassuring responses and never output robotic change logs."
                ),
                temperature=0.2,
                max_tokens=8192
            )

            if not isinstance(result, dict):
                raise ValueError("Invalid AI response")

            updated = result.get("updated_state")

            if not isinstance(updated, dict):
                raise ValueError("Missing updated_state")

            active_logo = new_logo or logo
            if active_logo:
                updated["logo"] = active_logo

            if "pages" in updated and isinstance(updated["pages"], list):
                nav_tabs = updated.get("navigation") or ["Home", "About", "Services", "Contact"]
                for p_idx, page in enumerate(updated["pages"]):
                    if not isinstance(page, dict):
                        continue
                    for s_idx, section in enumerate(page.get("sections", [])):
                        if not isinstance(section, dict):
                            continue
                        stype = section.get("type", "")
                        if stype in ["navbar", "footer"]:
                            section["title"] = b_name
                            if active_logo:
                                section["logo"] = active_logo
                            if stype == "navbar":
                                section["navigation"] = nav_tabs
                        elif stype == "hero":
                            if not section.get("image_url") or "placeholder" in section.get("image_url", ""):
                                section["image_url"] = WebsiteBuilderService.resolve_curated_image(
                                    category, section.get("image_prompt", category), s_idx, True
                                )
                        elif stype in ["about", "story"]:
                            if not section.get("image_url") or "placeholder" in section.get("image_url", ""):
                                section["image_url"] = WebsiteBuilderService.resolve_curated_image(
                                    category, section.get("image_prompt", f"about {category}"), s_idx, False
                                )
                        for itm_idx, itm in enumerate(section.get("items", [])):
                            if isinstance(itm, dict) and (not itm.get("image_url") or "placeholder" in itm.get("image_url", "")):
                                itm_prompt = itm.get("image_prompt") or itm.get("title") or category
                                itm["image_url"] = WebsiteBuilderService.resolve_curated_image(
                                    category, itm_prompt, itm_idx, False
                                )

            is_hero_image_req = any(w in lower_instruction for w in ["hero image", "header image", "cover image"])
            if is_hero_image_req and "pages" in updated and isinstance(updated["pages"], list):
                for page in updated["pages"]:
                    if isinstance(page, dict):
                        for s in page.get("sections", []):
                            if isinstance(s, dict) and s.get("type") == "hero":
                                s["image_url"] = WebsiteBuilderService.resolve_curated_image(
                                    category, f"{b_name} {category} storefront", 2, True
                                )

            if is_logo_request:
                if lang == "hi":
                    result["message"] = f"मैंने आपकी दुकान '{b_name}' के लिए नया लोगो बनाकर वेबसाइट के नेवबार और फुटर में जोड़ दिया है। अब यह आपको वेबसाइट में स्पष्ट दिखेगा!"
                elif lang == "hinglish":
                    result["message"] = f"Maine aapki dukaan '{b_name}' ke hisab se naya logo generate karke navbar aur footer me laga diya hai. Ab yeh aapko website me saaf dikhega!"
                else:
                    result["message"] = f"I have generated and updated a customized logo for '{b_name}' across your website header and footer. It is now clearly visible on your website!"

            WebsiteBuilderService.add_user_message(session, instruction)
            polished_edit_msg = await WebsiteChatAssistant.craft_reply(
                session=session,
                user_message=instruction,
                base_reply=str(result.get("message") or "Your website has been updated!"),
                step_key="post_gen_ai_edit",
                step_goal="Warmly confirm the requested edit and ensure no repeated phrasing from recent AI messages",
                lang=lang,
                use_llm=True,
            )
            result["message"] = polished_edit_msg
            WebsiteBuilderService.add_ai_message(session, polished_edit_msg)
            await WebsiteBuilderService.save_session(session)

            if session.website_project_id:
                collection = await WebsiteBuilderService.get_project_collection()

                await collection.update_one(
                    {
                        "_id": ObjectId(session.website_project_id),
                        "user_id": user_id
                    },
                    {
                        "$set": {
                            "logo": active_logo,
                            "website_data": updated,
                            "pages": updated.get("pages", []),
                            "theme": updated.get("theme", {}),
                            "updated_at": datetime.now(timezone.utc)
                        },
                        "$inc": {"version": 1}
                    }
                )

            return result

        except Exception:
            logger.exception("Website edit failed")

            return {
                "action": "error",
                "message": (
                    "I couldn't apply that change. "
                    "Your existing website has not been changed."
                ),
                "updated_state": current_state
            }