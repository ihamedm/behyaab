"""Persian text normalization for indexing and queries.

The same function is applied to both indexed text and incoming queries so
that Persian/Arabic keyboard variants, half-spaces, digits and diacritics
collapse to one canonical form.
"""

from __future__ import annotations

import unicodedata

# Character-level variants -> canonical form. ZWNJ/ZWJ and other zero-width
# characters become spaces so "می‌رود" and "می رود" match; whitespace is
# collapsed afterwards.
_VARIANTS = {
    # Arabic yeh / alef maksura / yeh with hamza -> Persian yeh
    "\u064a": "\u06cc",
    "\u0649": "\u06cc",
    "\u0626": "\u06cc",
    # Arabic kaf -> Persian keheh
    "\u0643": "\u06a9",
    # Arabic teh marbuta / heh with yeh above -> heh
    "\u0629": "\u0647",
    "\u06c0": "\u0647",
    # Hamza on waw -> waw
    "\u0624": "\u0648",
    # Alef variants -> bare alef
    "\u0622": "\u0627",
    "\u0623": "\u0627",
    "\u0625": "\u0627",
    "\u0671": "\u0627",
    # Persian, Arabic-Indic and fullwidth digits -> ASCII digits
    **{chr(0x06F0 + i): str(i) for i in range(10)},
    **{chr(0x0660 + i): str(i) for i in range(10)},
    **{chr(0xFF10 + i): str(i) for i in range(10)},
    # Zero-width and space-like separators -> normal space
    "\u200c": " ",  # ZWNJ (نیم‌فاصله)
    "\u200d": " ",  # ZWJ
    "\u200b": " ",  # ZWSP
    "\u2060": " ",  # word joiner
    "\ufeff": " ",  # byte order mark
    "\u00a0": " ",  # no-break space
}

# Kashida / tatweel is purely decorative.
_TATWEEL = "\u0640"
_TABLE = str.maketrans({**_VARIANTS, _TATWEEL: None})


def normalize_persian(text: str) -> str:
    """Return the canonical search form of Persian text.

    - maps Arabic/Persian letter variants (ی/ک, alef forms, heh forms) to one form
    - turns ZWNJ and other zero-width separators into spaces
    - converts Persian/Arabic/fullwidth digits to ASCII digits
    - removes diacritics, tatweel and other combining marks
    - collapses whitespace and trims the ends
    """
    if not isinstance(text, str):
        raise TypeError("normalize_persian() expects a string")
    if not text:
        return ""
    mapped = text.translate(_TABLE)
    without_marks = "".join(ch for ch in mapped if unicodedata.category(ch) != "Mn")
    return " ".join(without_marks.split())
