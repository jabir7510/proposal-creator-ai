"""Text measurement with the real metrics of the bundled font (no guessing by character count).

All units are points. Wrapping mirrors a word-wrapping text frame: break at spaces, and break a
word that is wider than the line by characters. A safety factor absorbs small differences between
this measurement and LibreOffice/PowerPoint layout.
"""

from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path

from PIL import ImageFont

_SCALE = 20  # load fonts at 20 px per pt for sub-point precision
LINE_FACTOR = 1.22  # Carlito/Calibri single line height (ascender + descender + line gap)
WIDTH_SAFETY = 0.96  # wrap as if the frame were 4 % narrower
BULLET_INDENT = 14.0  # hanging indent for bulleted paragraphs
ELLIPSIS = "…"


@dataclass(frozen=True)
class Para:
    text: str
    size: float
    bold: bool = False
    color: str = "202936"
    bullet: bool = False
    space_before: float = 0.0
    align: str = "left"  # left | center | right


@dataclass(frozen=True)
class Insets:
    left: float = 4.0
    right: float = 4.0
    top: float = 2.0
    bottom: float = 2.0


DEFAULT_INSETS = Insets()


@lru_cache(maxsize=64)
def _font(path: str, size_px: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(path, size_px)


class Measurer:
    def __init__(self, regular: Path, bold: Path) -> None:
        self._regular = str(regular)
        self._bold = str(bold)

    def width(self, text: str, size: float, bold: bool = False) -> float:
        font = _font(self._bold if bold else self._regular, round(size * _SCALE))
        return float(font.getlength(text)) / _SCALE

    @staticmethod
    def line_height(size: float) -> float:
        return size * LINE_FACTOR

    def wrap(self, text: str, width: float, size: float, bold: bool = False) -> list[str]:
        """Lines of `text` in a frame `width` points wide. Explicit newlines are kept."""
        limit = width * WIDTH_SAFETY
        lines: list[str] = []
        for raw in text.split("\n"):
            words = raw.split()
            if not words:
                lines.append("")
                continue
            current = ""
            for word in words:
                candidate = f"{current} {word}" if current else word
                if self.width(candidate, size, bold) <= limit:
                    current = candidate
                    continue
                if current:
                    lines.append(current)
                current = ""
                while self.width(word, size, bold) > limit:  # break an over-long word
                    cut = len(word)
                    while cut > 1 and self.width(word[:cut], size, bold) > limit:
                        cut -= 1
                    lines.append(word[:cut])
                    word = word[cut:]
                current = word
            lines.append(current)
        return lines

    def para_height(self, para: Para, frame_width: float) -> float:
        width = frame_width - (BULLET_INDENT if para.bullet else 0.0)
        lines = len(self.wrap(para.text, width, para.size, para.bold))
        return para.space_before + lines * self.line_height(para.size)

    def frame_height(
        self, paras: list[Para], box_width: float, insets: Insets = DEFAULT_INSETS
    ) -> float:
        inner = box_width - insets.left - insets.right
        body = sum(self.para_height(p, inner) for p in paras)
        return body + insets.top + insets.bottom

    def fits(
        self,
        paras: list[Para],
        box_width: float,
        box_height: float,
        insets: Insets = DEFAULT_INSETS,
    ) -> bool:
        return self.frame_height(paras, box_width, insets) <= box_height

    def shorten(
        self, para: Para, box_width: float, box_height: float, insets: Insets = DEFAULT_INSETS
    ) -> Para:
        """The longest word-prefix of `para` (ending in an ellipsis) that fits the box alone."""
        if self.fits([para], box_width, box_height, insets):
            return para
        words = para.text.split()
        low, high = 0, len(words)
        while low < high:
            mid = (low + high + 1) // 2
            candidate = replace(para, text=" ".join(words[:mid]) + ELLIPSIS)
            if self.fits([candidate], box_width, box_height, insets):
                low = mid
            else:
                high = mid - 1
        text = " ".join(words[:low]) + ELLIPSIS if low else ELLIPSIS
        return replace(para, text=text)


@lru_cache
def measurer_for(regular: Path, bold: Path) -> Measurer:
    return Measurer(regular, bold)
