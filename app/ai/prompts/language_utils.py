import re
from typing import Optional

_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")

# Distinct Hindi/Hinglish words written in Roman script (chosen to avoid false positives on normal English)
_HINGLISH_MARKERS = {
    "karo", "karna", "kijiye", "karke", "kiya", "kare", "karein",
    "banao", "banaye", "banayein", "banwa", "banwana", "banwao", "bana", "banake",
    "dikhao", "dikho", "dikhaye", "dekho",
    "rakho", "likho", "chahiye", "chaiye", "chahie",
    "mein", "hien", "hein", "hain", "hai", "hoga", "hogi", "honge",
    "apna", "apne", "apni", "hamara", "humara", "hamari", "mujhe", "mera", "meri", "mere",
    "isse", "isko", "iski", "iske", "isme", "unka", "unki", "unke",
    "wala", "wali", "wale", "bhaiya", "yaar", "yrr", "bhai",
    "mast", "dhamaka", "shandar", "shaandar", "jabardast", "zabardast", "badiya", "badhiya", "accha", "achha",
    "bohot", "bahut", "jaldi", "bilkul", "ekdum", "sabse", "sirf",
    "sath", "saath", "lekin", "kyunki", "kyuki", "kyu", "kya", "kaise", "kaisa", "kaisi",
    "tyohar", "diwali", "holi", "navratri", "rakhi", "shaadi", "dulhan", "saste", "muft", "chhoot",
    "jaisa", "jaisi", "jaise", "tarah", "liye", "upar", "niche", "neeche", "piche", "peeche",
    "waha", "yaha", "yahan", "wahan", "woh", "yeh", "iska", "thoda", "zyada", "jyada",
    "lagao", "laga", "hatao", "hata", "daal", "daalo", "dalo", "bhejo",
}


def detect_prompt_language(prompt_text: Optional[str], explicit_language: Optional[str] = None) -> str:
    """
    Infers the user's intended output language from the prompt itself when written in
    Hindi (Devanagari) or Hinglish, otherwise respects explicit_language (defaulting to English).
    """
    text = (prompt_text or "").strip()
    if text:
        if _DEVANAGARI_RE.search(text):
            return "Hindi"

        words = re.findall(r"[a-zA-Z]+", text.lower())
        hits = sum(1 for w in words if w in _HINGLISH_MARKERS)
        # "ke liye" bigram or 2+ Hinglish tokens reliably signals Hinglish
        if hits >= 2 or re.search(r"\bke\s+liye\b", text.lower()) or re.search(r"\bka\s+offer\b", text.lower()):
            return "Hinglish"

    lang = (explicit_language or "").strip()
    if not lang or lang.lower() == "auto":
        return "English"
    return lang


def is_hindi_or_hinglish(text: Optional[str]) -> bool:
    """Returns True if text contains Devanagari or clear Hinglish phrasing."""
    return detect_prompt_language(text, explicit_language="English") in ("Hindi", "Hinglish")
