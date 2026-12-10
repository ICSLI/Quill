"""Shared filesystem paths for source and portable packaged builds."""

from pathlib import Path
from typing import Optional


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
RESOURCES_DIR = PROJECT_ROOT / "resources"


def find_icon(*, prefer_alpha: bool = False) -> Optional[Path]:
    """Return the first existing application icon path."""
    names = ("icon_alpha.ico", "icon.ico") if prefer_alpha else ("icon.ico",)
    roots = (RESOURCES_DIR, PROJECT_ROOT / "_internal" / "resources")
    for root in roots:
        for name in names:
            candidate = root / name
            if candidate.is_file():
                return candidate
    return None
