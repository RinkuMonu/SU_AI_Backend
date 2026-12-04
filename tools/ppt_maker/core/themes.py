"""Shared color palettes, font mappings, and slide dimensions for PPTX, PDF, and PNG previews."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Tuple

RGBTuple = Tuple[int, int, int]


@dataclass(frozen=True)
class ThemePalette:
    """Color palette shared between `python-pptx` generation and Pillow previews."""

    name: str
    background: RGBTuple
    surface: RGBTuple
    surface_alt: RGBTuple
    primary_accent: RGBTuple
    secondary_accent: RGBTuple
    text_primary: RGBTuple
    text_secondary: RGBTuple
    border: RGBTuple
    success: RGBTuple
    is_dark: bool = True


THEMES: Dict[str, ThemePalette] = {
    "Deep Midnight": ThemePalette(
        name="Deep Midnight",
        background=(8, 18, 38),
        surface=(15, 28, 60),
        surface_alt=(22, 38, 78),
        primary_accent=(56, 189, 248),
        secondary_accent=(190, 50, 255),
        text_primary=(248, 250, 252),
        text_secondary=(186, 198, 224),
        border=(51, 78, 128),
        success=(52, 211, 153),
        is_dark=True,
    ),
    "Sunset Glow": ThemePalette(
        name="Sunset Glow",
        background=(26, 12, 30),
        surface=(46, 22, 44),
        surface_alt=(64, 30, 56),
        primary_accent=(251, 146, 60),
        secondary_accent=(240, 68, 155),
        text_primary=(255, 247, 242),
        text_secondary=(232, 198, 206),
        border=(116, 56, 92),
        success=(52, 211, 153),
        is_dark=True,
    ),
    "Emerald Growth": ThemePalette(
        name="Emerald Growth",
        background=(5, 28, 20),
        surface=(11, 48, 36),
        surface_alt=(18, 66, 48),
        primary_accent=(16, 185, 129),
        secondary_accent=(52, 211, 153),
        text_primary=(240, 253, 249),
        text_secondary=(180, 220, 208),
        border=(38, 102, 86),
        success=(110, 231, 183),
        is_dark=True,
    ),
    "Royal Amethyst": ThemePalette(
        name="Royal Amethyst",
        background=(19, 7, 40),
        surface=(38, 18, 74),
        surface_alt=(54, 26, 102),
        primary_accent=(192, 38, 211),
        secondary_accent=(168, 85, 247),
        text_primary=(250, 245, 255),
        text_secondary=(216, 198, 240),
        border=(98, 56, 156),
        success=(52, 211, 153),
        is_dark=True,
    ),
    "Minimalist Slate": ThemePalette(
        name="Minimalist Slate",
        background=(11, 15, 25),
        surface=(24, 33, 52),
        surface_alt=(36, 48, 74),
        primary_accent=(148, 163, 184),
        secondary_accent=(56, 189, 248),
        text_primary=(248, 250, 252),
        text_secondary=(184, 196, 214),
        border=(71, 85, 105),
        success=(52, 211, 153),
        is_dark=True,
    ),
    "Minimal Light": ThemePalette(
        name="Minimal Light",
        background=(248, 250, 252),
        surface=(255, 255, 255),
        surface_alt=(241, 245, 249),
        primary_accent=(37, 99, 235),
        secondary_accent=(124, 58, 237),
        text_primary=(15, 23, 42),
        text_secondary=(71, 85, 105),
        border=(203, 213, 225),
        success=(16, 185, 129),
        is_dark=False,
    ),
}

THEME_ALIASES: Dict[str, str] = {
    "royal purple": "Royal Amethyst",
    "emerald executive": "Emerald Growth",
    "sunset coral": "Sunset Glow",
    "oceanic blue": "Deep Midnight",
}

FONT_FAMILIES: Dict[str, Tuple[str, str]] = {
    # label -> (PowerPoint font name, Windows TTF base prefix)
    "Modern Sans": ("Segoe UI", "segoeui"),
    "Executive Serif": ("Georgia", "georgia"),
    "Bold Impact": ("Arial", "arial"),
    "Clean Geometric": ("Calibri", "calibri"),
    "Classic Serif": ("Georgia", "georgia"),
    "Bold Display": ("Arial", "arial"),
}

ASPECT_RATIOS: Dict[str, Tuple[float, float, int, int]] = {
    # label -> (pptx width inches, pptx height inches, preview width px, preview height px)
    "16:9 Widescreen": (13.333, 7.5, 1280, 720),
    "4:3 Standard": (10.0, 7.5, 1080, 810),
    "9:16 Vertical": (7.5, 13.333, 720, 1280),
}

DEFAULT_TEMPLATES = [
    {
        "title": "Business Pitch Deck",
        "presentation_type": "Pitch Deck",
        "category": "Business",
        "number_of_slides": 12,
    },
    {
        "title": "Marketing Strategy 2026",
        "presentation_type": "Marketing Strategy",
        "category": "Marketing",
        "number_of_slides": 15,
    },
    {
        "title": "Educational Workshop",
        "presentation_type": "Training & Workshop",
        "category": "Education",
        "number_of_slides": 10,
    },
    {
        "title": "Financial Q4 Report",
        "presentation_type": "Quarterly Report",
        "category": "Finance",
        "number_of_slides": 12,
    },
]


def get_theme(theme_name: str) -> ThemePalette:
    """Resolve a theme name or alias case-insensitively, defaulting to Deep Midnight."""
    if theme_name in THEMES:
        return THEMES[theme_name]
    normalized = theme_name.strip().lower()
    if normalized in THEME_ALIASES:
        return THEMES[THEME_ALIASES[normalized]]
    for key, palette in THEMES.items():
        if key.lower() == normalized:
            return palette
    return THEMES["Deep Midnight"]


def get_font_spec(font_style: str) -> Tuple[str, str]:
    """Return `(pptx_font_name, windows_ttf_stem)` for the requested font style."""
    if font_style in FONT_FAMILIES:
        return FONT_FAMILIES[font_style]
    normalized = font_style.strip().lower()
    for key, spec in FONT_FAMILIES.items():
        if key.lower() == normalized:
            return spec
    return FONT_FAMILIES["Modern Sans"]


def get_dimensions(aspect_ratio: str) -> Tuple[float, float, int, int]:
    """Return `(width_in, height_in, preview_w_px, preview_h_px)` for the aspect ratio."""
    if "4:3" in aspect_ratio:
        return ASPECT_RATIOS["4:3 Standard"]
    if "9:16" in aspect_ratio:
        return ASPECT_RATIOS["9:16 Vertical"]
    return ASPECT_RATIOS["16:9 Widescreen"]


def get_options_payload(
    section: str = "all",
    category: str | None = None,
    theme: str | None = None,
    search: str | None = None,
) -> dict:
    """Return frontend/Swagger options and templates with optional filtering."""
    all_themes = [
        {
            "name": palette.name,
            "background": list(palette.background),
            "primary_accent": list(palette.primary_accent),
            "secondary_accent": list(palette.secondary_accent),
            "is_dark": palette.is_dark,
        }
        for palette in THEMES.values()
    ]
    templates = list(DEFAULT_TEMPLATES)

    if category:
        cat_lower = category.strip().lower()
        templates = [t for t in templates if str(t.get("category", "")).lower() == cat_lower]

    if theme:
        theme_lower = theme.strip().lower()
        all_themes = [t for t in all_themes if t["name"].lower() == theme_lower]

    if search:
        q = search.strip().lower()
        templates = [
            t
            for t in templates
            if q in str(t.get("title", "")).lower()
            or q in str(t.get("category", "")).lower()
            or q in str(t.get("presentation_type", "")).lower()
        ]
        all_themes = [t for t in all_themes if q in t["name"].lower()]

    payload = {
        "themes": all_themes,
        "font_styles": ["Modern Sans", "Executive Serif", "Bold Impact"],
        "aspect_ratios": list(ASPECT_RATIOS.keys()),
        "tones": ["Professional", "Inspiring", "Persuasive", "Conversational", "Technical"],
        "content_densities": ["Concise", "Balanced", "In-Depth"],
        "presentation_types": [
            "Pitch Deck",
            "Business Sales",
            "Marketing Strategy",
            "Training & Workshop",
            "Quarterly Report",
        ],
        "categories": ["Business", "Marketing", "Education", "Finance", "Technology"],
        "languages": ["English", "Hinglish", "Hindi", "Marathi", "Gujarati"],
        "templates": templates,
    }

    if section and section != "all" and section in payload:
        return {section: payload[section]}
    return payload
