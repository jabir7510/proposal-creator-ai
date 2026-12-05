"""Design tokens from `assets/brand/tokens.yaml`: the only source of colours, fonts and logo."""

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml

# backend/app/proposals/render/tokens.py -> repository root. The documents image keeps the same
# relative layout (/srv/backend/app and /srv/assets).
ASSETS_DIR = Path(__file__).resolve().parents[4] / "assets"
TOKENS_FILE = ASSETS_DIR / "brand" / "tokens.yaml"


@dataclass(frozen=True)
class Tokens:
    template_version: str
    company_name: str
    tagline: str
    logo_path: Path | None  # None: the template shows an explicit "logo placeholder"
    logo_aspect: float  # width / height
    primary_blue: str
    accent_orange: str
    dark_text: str
    muted_text: str
    background: str
    light_surface: str
    border: str
    warning_fill: str
    font_heading: str
    font_body: str
    font_regular_path: Path
    font_bold_path: Path
    confidentiality_label: str


def _hex(value: object) -> str:
    text = str(value).lstrip("#").upper()
    if len(text) != 6 or any(c not in "0123456789ABCDEF" for c in text):
        raise ValueError(f"invalid colour token {value!r}")
    return text


def _png_aspect(path: Path) -> float:
    header = path.read_bytes()[:24]
    if header[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("logo must be a PNG file")
    width = int.from_bytes(header[16:20], "big")
    height = int.from_bytes(header[20:24], "big")
    return width / height


@lru_cache
def load_tokens(path: Path = TOKENS_FILE) -> Tokens:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    brand = raw["brand"]
    base = path.parent
    logo = base / brand["logo"] if brand.get("logo") else None
    if logo is not None and not logo.is_file():
        logo = None
    fonts = brand["font_files"]
    return Tokens(
        template_version=str(raw["template_version"]),
        company_name=str(brand["company_name"]),
        tagline=str(brand["tagline"]),
        logo_path=logo,
        logo_aspect=_png_aspect(logo) if logo else 4.0,
        primary_blue=_hex(brand["primary_blue"]),
        accent_orange=_hex(brand["accent_orange"]),
        dark_text=_hex(brand["dark_text"]),
        muted_text=_hex(brand["muted_text"]),
        background=_hex(brand["background"]),
        light_surface=_hex(brand["light_surface"]),
        border=_hex(brand["border"]),
        warning_fill=_hex(brand["warning_fill"]),
        font_heading=str(brand["font_heading"]),
        font_body=str(brand["font_body"]),
        font_regular_path=(base / fonts["regular"]).resolve(),
        font_bold_path=(base / fonts["bold"]).resolve(),
        confidentiality_label=str(raw["confidentiality_label"]),
    )
