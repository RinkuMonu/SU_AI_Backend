import hashlib
import re
from typing import Dict, Optional, Tuple

LAYOUT_ARCHETYPES: Dict[str, Dict[str, str]] = {
    "dark_tech": {
        "layout_variant": "dark_tech",
        "font": "Outfit",
        "button_radius": "0.75rem",
        "surface_mode": "dark",
        "default_palette": ("#38BDF8", "#0F172A", "#A855F7"),
    },
    "editorial_luxury": {
        "layout_variant": "editorial_luxury",
        "font": "Playfair Display",
        "button_radius": "0.25rem",
        "surface_mode": "ivory",
        "default_palette": ("#92400E", "#451A03", "#D97706"),
    },
    "organic_earth": {
        "layout_variant": "organic_earth",
        "font": "Poppins",
        "button_radius": "9999px",
        "surface_mode": "sage",
        "default_palette": ("#15803D", "#14532D", "#F59E0B"),
    },
    "vibrant_bistro": {
        "layout_variant": "vibrant_bistro",
        "font": "Outfit",
        "button_radius": "0.85rem",
        "surface_mode": "warm",
        "default_palette": ("#C2410C", "#7C2D12", "#F59E0B"),
    },
    "minimal_studio": {
        "layout_variant": "minimal_studio",
        "font": "Plus Jakarta Sans",
        "button_radius": "0.5rem",
        "surface_mode": "light",
        "default_palette": ("#2563EB", "#1E293B", "#06B6D4"),
    },
    "bold_commerce": {
        "layout_variant": "bold_commerce",
        "font": "Montserrat",
        "button_radius": "0.65rem",
        "surface_mode": "crisp",
        "default_palette": ("#7C3AED", "#1E1B4B", "#EC4899"),
    },
}

# Category -> ordered list of 3 distinct archetypes (matching template 1, 2, 3)
_CATEGORY_LAYOUT_ROTATION = [
    (["server", "cloud", "host", "datacenter", "software", "saas", "ai tool", "ai agent", "ai platform", "tech", "cyber", "it agency", "it service"], ["dark_tech", "minimal_studio", "bold_commerce"]),
    (["gym", "fitness", "workout", "athlet", "crossfit", "sport"], ["dark_tech", "bold_commerce", "organic_earth"]),
    (["jewel", "gold", "diamond", "bridal", "luxury", "salon", "spa", "fashion", "boutique", "saree", "lehenga", "real estate", "villa", "architect", "interior"], ["editorial_luxury", "minimal_studio", "dark_tech"]),
    (["flower", "florist", "bloom", "farm", "resort", "yoga", "ayurveda", "wellness", "organic", "plant", "nursery"], ["organic_earth", "editorial_luxury", "minimal_studio"]),
    (["sweet", "mithai", "bakery", "cake", "restaurant", "cafe", "bistro", "food", "dining", "coffee", "cater", "tea", "korean"], ["vibrant_bistro", "editorial_luxury", "bold_commerce"]),
    (["medical", "clinic", "pharma", "doctor", "dental", "hospital", "health", "education", "school", "coach", "academy", "tutor", "consult", "legal"], ["minimal_studio", "organic_earth", "bold_commerce"]),
    (["stationery", "book", "grocery", "kirana", "shoe", "footwear", "electronic", "mobile", "auto", "garage", "shop", "store"], ["bold_commerce", "minimal_studio", "dark_tech"]),
]

_ALL_LAYOUT_ORDER = [
    "dark_tech",
    "editorial_luxury",
    "organic_earth",
    "vibrant_bistro",
    "minimal_studio",
    "bold_commerce",
]


def resolve_design_system(
    text: str = "",
    category: str = "",
    brand_guidelines: Optional[dict] = None,
    template_id: Optional[str] = None,
    template_name: Optional[str] = None,
    custom_prompt: Optional[str] = None,
) -> dict:
    """
    Resolves a distinct visual layout archetype, font pairing, button geometry,
    and color palette tailored to the business category, selected template option,
    and explicit design cues in the user's prompt.
    """
    brand = brand_guidelines or {}
    combined = f"{category} {template_id or ''} {template_name or ''} {custom_prompt or ''} {text}".lower()

    # 1. Pick rotation list for this industry
    rotation = None
    cat_low = (category or "").lower()
    for keywords, variants in _CATEGORY_LAYOUT_ROTATION:
        if any(k in cat_low or k in combined for k in keywords):
            rotation = variants
            break

    if not rotation:
        # Deterministic rotation varied by category hash so unseen categories don't all look alike
        digest = int(hashlib.md5((cat_low or combined or "biz").encode("utf-8")).hexdigest()[:4], 16)
        start = digest % len(_ALL_LAYOUT_ORDER)
        rotation = [
            _ALL_LAYOUT_ORDER[start % len(_ALL_LAYOUT_ORDER)],
            _ALL_LAYOUT_ORDER[(start + 2) % len(_ALL_LAYOUT_ORDER)],
            _ALL_LAYOUT_ORDER[(start + 4) % len(_ALL_LAYOUT_ORDER)],
        ]

    # 2. Check explicit template index (-1, -2, -3) or prompt visual cues
    chosen_variant = rotation[0]
    t_id = str(template_id or "").lower()
    if t_id.endswith("-2") or "minimal" in combined or "clean" in combined or "classic" in combined:
        chosen_variant = rotation[1]
    elif t_id.endswith("-3") or "bold" in combined or "urban" in combined or "modern" in combined:
        chosen_variant = rotation[2]

    # Explicit user style overrides from prompt/template name
    if any(w in combined for w in ["dark mode", "dark theme", "neon", "cyber", "futuristic", "black background", "काला थीम", "डार्क"]):
        chosen_variant = "dark_tech"
    elif any(w in combined for w in ["luxury", "royal", "premium serif", "editorial", "शाही", "लग्जरी", "रॉयल"]):
        chosen_variant = "editorial_luxury"
    elif any(w in combined for w in ["nature", "organic", "eco-friendly", "ecology", "green theme", "botanical", "प्राकृतिक"]):
        chosen_variant = "organic_earth"
    elif any(w in combined for w in ["festive", "traditional", "bistro", "culinary", "पारंपरिक", "त्योहार"]):
        chosen_variant = "vibrant_bistro"
    elif any(w in combined for w in ["bold commerce", "bold ecommerce", "vibrant store", "flash sale"]):
        chosen_variant = "bold_commerce"

    spec = LAYOUT_ARCHETYPES.get(chosen_variant, LAYOUT_ARCHETYPES["minimal_studio"])
    default_primary, default_secondary, default_accent = spec["default_palette"]

    # Category-tuned base colors when not overridden by Brand Kit
    cat_palettes = {
        "servers & cloud hosting": ("#0284C7", "#0F172A", "#38BDF8"),
        "farm house & resort": ("#15803D", "#14532D", "#F59E0B"),
        "stationery & books": ("#4338CA", "#1E1B4B", "#06B6D4"),
        "korean sweet shop": ("#EC4899", "#9D174D", "#FCD34D"),
        "grocery & kirana": ("#059669", "#065F46", "#F97316"),
        "medical & clinic": ("#0284C7", "#0369A1", "#10B981"),
        "automotive & garage": ("#DC2626", "#111827", "#F59E0B"),
        "education & coaching": ("#2563EB", "#1E40AF", "#F59E0B"),
        "indian sweet shop": ("#9A3412", "#7C2D12", "#F59E0B"),
        "flower shop": ("#BE185D", "#166534", "#F9A8D4"),
        "gym & fitness": ("#EA580C", "#111827", "#10B981"),
        "restaurant": ("#991B1B", "#451A03", "#F59E0B"),
        "clothing": ("#1E293B", "#334155", "#DB2777"),
        "beauty salon": ("#BE185D", "#831843", "#F9A8D4"),
        "jewellery": ("#92400E", "#451A03", "#FBBF24"),
        "real estate": ("#0F766E", "#134E4A", "#D97706"),
        "technology": ("#2563EB", "#0F172A", "#06B6D4"),
    }
    matched_pal = None
    for k, v in cat_palettes.items():
        if k in cat_low or cat_low in k:
            matched_pal = v
            break

    primary = brand.get("primary_color")
    secondary = brand.get("secondary_color")
    accent = brand.get("accent_color")
    if not (primary and str(primary).startswith("#")):
        primary, secondary, accent = matched_pal or (default_primary, default_secondary, default_accent)

    return {
        "primary": primary,
        "secondary": secondary or primary,
        "accent": accent or default_accent,
        "font": brand.get("font") or spec["font"],
        "button_radius": spec["button_radius"],
        "layout_variant": spec["layout_variant"],
        "surface_mode": spec["surface_mode"],
    }


_SCRIPT_RANGES = [
    ("gu", re.compile(r"[\u0A80-\u0AFF]")),  # Gujarati
    ("pa", re.compile(r"[\u0A00-\u0A7F]")),  # Gurmukhi / Punjabi
    ("bn", re.compile(r"[\u0980-\u09FF]")),  # Bengali
    ("ta", re.compile(r"[\u0B80-\u0BFF]")),  # Tamil
    ("te", re.compile(r"[\u0C00-\u0C7F]")),  # Telugu
    ("kn", re.compile(r"[\u0C80-\u0CFF]")),  # Kannada
    ("ml", re.compile(r"[\u0D00-\u0D7F]")),  # Malayalam
]

_MARATHI_DEVANAGARI_HINTS = (
    "माझं", "माझी", "माझा", "आमचं", "आमची", "आमचा", "आम्ही", "बनवा", "मराठी",
    "पुणे", "मुंबई", "नागपूर", "कोल्हापूर", "व्यवसाय", "आहे", "नाही", "मिळेल",
)

_HINGLISH_MARKERS = {
    "mera", "meri", "mere", "hai", "hain", "hein", "hien", "hoon", "hum", "humara", "humari", "hamara",
    "bana", "banao", "banado", "banani", "banwana", "banwao", "banake", "kardo", "karo", "karna",
    "chahiye", "chaiye", "dukaan", "dukan", "dhanda", "vyapar", "dost", "bhai", "naam",
    "kya", "kaise", "nahi", "haan", "theek", "accha", "acha", "achha", "yeh", "woh",
    "wala", "wali", "wale", "kripya", "aap", "tum", "lekin", "batao", "bhej", "chalega",
    "aur", "pe", "mein", "se", "sirf", "mithai", "shuru", "kaam", "badhiya", "badiya",
    "sundar", "rang", "badal", "badlo", "ka", "ki", "ke", "apna", "apni", "apne", "ke liye",
    "mast", "dhamaka", "saste", "bechte", "milta", "milti",
}

_LANGUAGE_PACKS: Dict[str, dict] = {
    "en": {
        "name": "English",
        "llm_rule": "Write ALL visible website copy (navbar, hero, stats, features, products, about, testimonials, FAQ, CTA, contact, footer) in crisp, natural, high-converting English.",
        "home": "Home",
        "about": "About",
        "products": "Products",
        "services": "Services",
        "contact": "Contact",
        "explore": "Explore Offerings",
        "about_cta": "Our Story",
        "why_choose": "Why Choose Us",
        "testimonials_title": "What Our Customers Say",
        "faq_title": "Frequently Asked Questions",
        "cta_btn": "Get in Touch",
    },
    "hi": {
        "name": "Hindi (Devanagari)",
        "llm_rule": "CRITICAL: Write ALL visible website content (navigation tab names, hero headline, subtitle, buttons, stats labels/values, feature titles & descriptions, product/service titles & descriptions, about story, customer testimonials, FAQ questions & answers, CTA banner, contact details) strictly in natural, fluent, modern Hindi using Devanagari script (हिन्दी). Keep JSON keys in English.",
        "home": "होम",
        "about": "हमारे बारे में",
        "products": "उत्पाद",
        "services": "सेवाएं",
        "contact": "संपर्क करें",
        "explore": "अभी देखें",
        "about_cta": "हमारी कहानी",
        "why_choose": "हमें क्यों चुनें",
        "testimonials_title": "ग्राहकों के विचार",
        "faq_title": "अक्सर पूछे जाने वाले प्रश्न",
        "cta_btn": "संपर्क करें",
    },
    "hinglish": {
        "name": "Hinglish",
        "llm_rule": "CRITICAL: Write ALL visible website content (navigation tabs, hero headline, subtitle, buttons, stats, features, products/services, about story, testimonials, FAQ, CTA, contact) in natural, trendy, conversational Hinglish (Indian Hindi written cleanly in Roman/English letters mixed with everyday business words, e.g. 'Apne Business Ko Online Le Jayein'). Keep JSON keys in English.",
        "home": "Home",
        "about": "Hamare Baare Mein",
        "products": "Products",
        "services": "Services",
        "contact": "Sampark Karein",
        "explore": "Abhi Dekhein",
        "about_cta": "Hamari Kahani",
        "why_choose": "Humein Kyun Chunein",
        "testimonials_title": "Customers Kya Kehte Hain",
        "faq_title": "Aksar Puche Jaane Wale Sawal",
        "cta_btn": "Abhi Baat Karein",
    },
    "mr": {
        "name": "Marathi (मराठी)",
        "llm_rule": "CRITICAL: Write ALL visible website content (navigation tabs, hero, stats, features, products/services, about, testimonials, FAQ, CTA, contact) strictly in authentic, fluent Marathi (मराठी Devanagari script). Keep JSON keys in English.",
        "home": "मुख्यपृष्ठ",
        "about": "आमच्याबद्दल",
        "products": "उत्पादने",
        "services": "सेवा",
        "contact": "संपर्क",
        "explore": "आता पहा",
        "about_cta": "आमची ओळख",
        "why_choose": "आम्हालाच का निवडावे",
        "testimonials_title": "ग्राहकांचे अनुभव",
        "faq_title": "नेहमी विचारले जाणारे प्रश्न",
        "cta_btn": "संपर्क साधा",
    },
    "gu": {
        "name": "Gujarati (ગુજરાતી)",
        "llm_rule": "CRITICAL: Write ALL visible website content (navigation tabs, hero, stats, features, products/services, about, testimonials, FAQ, CTA, contact) strictly in authentic, natural Gujarati (ગુજરાતી script). Keep JSON keys in English.",
        "home": "હોમ",
        "about": "અમારા વિશે",
        "products": "પ્રોડક્ટ્સ",
        "services": "સેવાઓ",
        "contact": "સંપર્ક",
        "explore": "હવે જુઓ",
        "about_cta": "અમારી વાર્તા",
        "why_choose": "અમને કેમ પસંદ કરશો",
        "testimonials_title": "ગ્રાહકોના અભિપ્રાયો",
        "faq_title": "વારંવાર પૂછાતા પ્રશ્નો",
        "cta_btn": "સંપર્ક કરો",
    },
    "pa": {
        "name": "Punjabi (ਪੰਜਾਬੀ)",
        "llm_rule": "CRITICAL: Write ALL visible website content strictly in authentic, natural Punjabi (Gurmukhi script ਪੰਜਾਬੀ). Keep JSON keys in English.",
        "home": "ਹੋਮ",
        "about": "ਸਾਡੇ ਬਾਰੇ",
        "products": "ਉਤਪਾਦ",
        "services": "ਸੇਵਾਵਾਂ",
        "contact": "ਸੰਪਰਕ",
        "explore": "ਹੁਣੇ ਦੇਖੋ",
        "about_cta": "ਸਾਡੀ ਕਹਾਣੀ",
        "why_choose": "ਸਾਨੂੰ ਕਿਉਂ ਚੁਣੋ",
        "testimonials_title": "ਗਾਹਕਾਂ ਦੇ ਵਿਚਾਰ",
        "faq_title": "ਅਕਸਰ ਪੁੱਛੇ ਜਾਣ ਵਾਲੇ ਸਵਾਲ",
        "cta_btn": "ਸੰਪਰਕ ਕਰੋ",
    },
    "bn": {
        "name": "Bengali (বাংলা)",
        "llm_rule": "CRITICAL: Write ALL visible website content strictly in authentic, natural Bengali (বাংলা script). Keep JSON keys in English.",
        "home": "হোম",
        "about": "আমাদের সম্পর্কে",
        "products": "পণ্য",
        "services": "সেবাসমূহ",
        "contact": "যোগাযোগ",
        "explore": "এখনই দেখুন",
        "about_cta": "আমাদের গল্প",
        "why_choose": "কেন আমাদের বেছে নেবেন",
        "testimonials_title": "গ্রাহকদের মতামত",
        "faq_title": "সচরাচর জিজ্ঞাসিত প্রশ্ন",
        "cta_btn": "যোগাযোগ করুন",
    },
    "ta": {
        "name": "Tamil (தமிழ்)",
        "llm_rule": "CRITICAL: Write ALL visible website content strictly in authentic, natural Tamil (தமிழ் script). Keep JSON keys in English.",
        "home": "முகப்பு",
        "about": "எங்களைப் பற்றி",
        "products": "தயாரிப்புகள்",
        "services": "சேவைகள்",
        "contact": "தொடர்பு",
        "explore": "இப்போது பார்க்கவும்",
        "about_cta": "எங்கள் கதை",
        "why_choose": "ஏன் எங்களை தேர்வு செய்ய வேண்டும்",
        "testimonials_title": "வாடிக்கையாளர் கருத்துக்கள்",
        "faq_title": "அடிக்கடி கேட்கப்படும் கேள்விகள்",
        "cta_btn": "தொடர்பு கொள்ள",
    },
    "te": {
        "name": "Telugu (తెలుగు)",
        "llm_rule": "CRITICAL: Write ALL visible website content strictly in authentic, natural Telugu (తెలుగు script). Keep JSON keys in English.",
        "home": "హోమ్",
        "about": "మా గురించి",
        "products": "ఉత్పత్తులు",
        "services": "సేవలు",
        "contact": "సంప్రదించండి",
        "explore": "ఇప్పుడే చూడండి",
        "about_cta": "మా కథ",
        "why_choose": "మమ్మల్ని ఎందుకు ఎంచుకోవాలి",
        "testimonials_title": "కస్టమర్ అభిప్రాయాలు",
        "faq_title": "తరచుగా అడిగే ప్రశ్నలు",
        "cta_btn": "సంప్రదించండి",
    },
    "kn": {
        "name": "Kannada (ಕನ್ನಡ)",
        "llm_rule": "CRITICAL: Write ALL visible website content strictly in authentic, natural Kannada (ಕನ್ನಡ script). Keep JSON keys in English.",
        "home": "ಮುಖಪುಟ",
        "about": "ನಮ್ಮ ಬಗ್ಗೆ",
        "products": "ಉತ್ಪನ್ನಗಳು",
        "services": "ಸೇವೆಗಳು",
        "contact": "ಸಂಪರ್ಕಿಸಿ",
        "explore": "ಈಗ ನೋಡಿ",
        "about_cta": "ನಮ್ಮ ಕಥೆ",
        "why_choose": "ನಮ್ಮನ್ನು ಏಕೆ ಆರಿಸಬೇಕು",
        "testimonials_title": "ಗ್ರಾಹಕರ ಅಭಿಪ್ರಾಯಗಳು",
        "faq_title": "ಪದೇ ಪದೇ ಕೇಳಲಾಗುವ ಪ್ರಶ್ನೆಗಳು",
        "cta_btn": "ಸಂಪರ್ಕಿಸಿ",
    },
    "ml": {
        "name": "Malayalam (മലയാളം)",
        "llm_rule": "CRITICAL: Write ALL visible website content strictly in authentic, natural Malayalam (മലയാളം script). Keep JSON keys in English.",
        "home": "ഹോം",
        "about": "ഞങ്ങളെക്കുറിച്ച്",
        "products": "ഉൽപ്പന്നങ്ങൾ",
        "services": "സേവനങ്ങൾ",
        "contact": "ബന്ധപ്പെടുക",
        "explore": "ഇപ്പോൾ കാണുക",
        "about_cta": "ഞങ്ങളുടെ കഥ",
        "why_choose": "എന്തുകൊണ്ട് ഞങ്ങളെ തിരഞ്ഞെടുക്കണം",
        "testimonials_title": "ഉപഭോക്താക്കളുടെ അഭിപ്രായങ്ങൾ",
        "faq_title": "പതിവായി ചോദിക്കുന്ന ചോദ്യങ്ങൾ",
        "cta_btn": "ബന്ധപ്പെടുക",
    },
}


def detect_site_language(text: str, current_lang: str = "en") -> str:
    """
    Detects user's local language across Indian regional scripts, Devanagari Hindi/Marathi,
    Hinglish, explicit language requests, or English.
    """
    norm_cur = (current_lang or "en").strip().lower()
    if norm_cur in ("english", "en-us", "en-in"):
        norm_cur = "en"
    elif norm_cur in ("hindi", "hi-in"):
        norm_cur = "hi"
    elif norm_cur in ("marathi",):
        norm_cur = "mr"
    elif norm_cur in ("gujarati",):
        norm_cur = "gu"
    elif norm_cur in ("punjabi",):
        norm_cur = "pa"
    elif norm_cur in ("bengali", "bangla"):
        norm_cur = "bn"
    elif norm_cur in ("tamil",):
        norm_cur = "ta"
    elif norm_cur in ("telugu",):
        norm_cur = "te"
    elif norm_cur in ("kannada",):
        norm_cur = "kn"
    elif norm_cur in ("malayalam",):
        norm_cur = "ml"

    if not text or not text.strip():
        return norm_cur if norm_cur in _LANGUAGE_PACKS else "en"

    low = text.lower()

    # 1. Non-Devanagari regional Indian scripts
    for code, regex in _SCRIPT_RANGES:
        if regex.search(text):
            return code

    # 2. Devanagari: differentiate Marathi vs Hindi
    if re.search(r"[\u0900-\u097F]", text):
        if any(m in text for m in _MARATHI_DEVANAGARI_HINTS):
            return "mr"
        return "hi"

    # 3. Explicit language requests written in Latin text
    explicit_map = [
        ("marathi", "mr"),
        ("gujarati", "gu"),
        ("punjabi", "pa"),
        ("bengali", "bn"),
        ("bangla", "bn"),
        ("tamil", "ta"),
        ("telugu", "te"),
        ("kannada", "kn"),
        ("malayalam", "ml"),
        ("hinglish", "hinglish"),
    ]
    for kw, code in explicit_map:
        if re.search(rf"\b{kw}\b", low):
            return code
    if re.search(r"\b(in hindi|hindi me|hindi mein|hindi language|pure hindi)\b", low):
        return "hi"
    if re.search(r"\b(in english|english me|english mein)\b", low):
        return "en"

    # 4. Romanized Hinglish detection
    words = set(re.findall(r"[a-zA-Z]+", low))
    if len(words.intersection(_HINGLISH_MARKERS)) >= 1:
        return "hinglish"

    if norm_cur in _LANGUAGE_PACKS and norm_cur != "en" and len(words) <= 5:
        return norm_cur

    return norm_cur if norm_cur in _LANGUAGE_PACKS and norm_cur != "en" and any(w in ("ok", "yes", "haan", "ha", "ji", "build", "website", "generate") for w in words) else "en"


def get_language_pack(lang: str) -> dict:
    return _LANGUAGE_PACKS.get((lang or "en").lower(), _LANGUAGE_PACKS["en"])
