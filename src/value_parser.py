"""
value_parser.py  –  Convert SPICE suffix notation to float.

Examples:
    parse_value("10k")     → 10000.0
    parse_value("1n")      → 1e-9
    parse_value("100K")    → 100000.0
    parse_value("10Meg")   → 1e7
    parse_value("2.2u")    → 2.2e-6
    parse_value("100nF")   → 1e-7   (F = Farads unit, stripped)
    parse_value("10mH")    → 0.01   (H = Henries unit, stripped)
    parse_value("470Ohm")  → 470.0  (Ohm stripped)
    parse_value("1kΩ")     → 1000.0 (Ω stripped)
"""

import re

# ── Unit suffixes to strip before parsing the multiplier ─────────────────────
#
# Uppercase F (Farads) and uppercase H (Henries) are unit labels, not SPICE
# multipliers.  Lowercase 'f' IS the femto (1e-15) multiplier and must NOT
# be stripped.  Ω and Ohm/ohm/Ohms are always unit labels.
#
# Order: longer patterns before shorter so "Ohms" is matched before "Ohm".

_UNIT_STRIP_RE = re.compile(
    r'(?:'
    r'[Oo][Hh][Mm]s?'   # Ohm, Ohms, ohm, ohms
    r'|\u03a9'           # Ω  capital omega  U+03A9
    r'|F'                # F  Farads  (uppercase only — lowercase f = femto)
    r'|H'                # H  Henries (uppercase only)
    r')$'
)

# ── Multiplier suffixes ───────────────────────────────────────────────────────
#
# Meg must precede G: the value "10Meg" ends in 'g', which would otherwise
# match the [Gg] (Giga) pattern first.

_SUFFIXES = [
    (re.compile(r'[Tt]$'),           1e12),
    (re.compile(r'[Mm]eg$', re.I),   1e6),    # before [Gg]
    (re.compile(r'[Gg]$'),           1e9),
    (re.compile(r'[Kk]$'),           1e3),
    (re.compile(r'm$'),              1e-3),
    (re.compile(r'[Uu]$'),           1e-6),
    (re.compile(r'\u00b5$'),         1e-6),    # µ micro sign  (belt-and-braces)
    (re.compile(r'\u03bc$'),         1e-6),    # μ greek mu    (belt-and-braces)
    (re.compile(r'[Nn]$'),           1e-9),
    (re.compile(r'[Pp]$'),           1e-12),
    (re.compile(r'[Ff]$'),           1e-15),   # lowercase f = femto
]


def parse_value(s: str) -> float:
    """
    Parse a SPICE component value string and return a float.
    Raises ValueError if the string cannot be parsed.
    """
    s = s.strip()

    # Strip trailing unit label (F, H, Ω, Ohm) before matching multiplier
    s = _UNIT_STRIP_RE.sub('', s).strip()

    for pattern, multiplier in _SUFFIXES:
        if pattern.search(s):
            numeric = pattern.sub('', s)
            return float(numeric) * multiplier

    return float(s)


def value_to_python(raw: str) -> str:
    """
    Return a Python float literal string for a SPICE value.
    e.g. "10k" → "10e3", "1n" → "1e-9"
    """
    return repr(parse_value(raw))
