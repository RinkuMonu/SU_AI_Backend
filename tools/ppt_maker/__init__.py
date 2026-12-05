"""Modular AI PPT Maker package inside `SU_AI_Backend/tools/ppt_maker`."""

from __future__ import annotations

import os
import sys


def ensure_pptx_importable() -> None:
    """Make `python-pptx` importable when running from `.venv` without altering it."""
    try:
        import pptx  # noqa: F401
        return
    except ImportError:
        pass

    base_site_packages = os.path.join(sys.base_prefix, "Lib", "site-packages")
    if os.path.isdir(base_site_packages) and base_site_packages not in sys.path:
        sys.path.append(base_site_packages)


ensure_pptx_importable()
