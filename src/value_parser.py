"""
value_parser.py  –  Convert SPICE suffix notation to float.

Examples:
    parse_value("10k")    → 10000.0
    parse_value("1n")     → 1e-9
    parse_value("100K")   → 100000.0
    parse_value("10Meg")  → 1e7
    parse_value("2.2u")   → 2.2e-6
"""

import re

_SUFFIXES = [
    (re.compile(r'[Tt]$'),           1e12),
    (re.compile(r'[Mm]eg$', re.I),   1e6),   # must precede [Gg] — 'Meg' ends in 'g'
    (re.compile(r'[Gg]$'),           1e9),
    (re.compile(r'[Kk]$'),           1e3),
    (re.compile(r'm$'),              1e-3),
    (re.compile(r'[Uu]$'),           1e-6),
    (re.compile(r'\u00b5$'),         1e-6),   # µ micro sign  (should be pre-replaced, belt+braces)
    (re.compile(r'\u03bc$'),         1e-6),   # μ greek mu    (same)
    (re.compile(r'[Nn]$'),           1e-9),
    (re.compile(r'[Pp]$'),           1e-12),
    (re.compile(r'[Ff]$'),           1e-15),
]


def parse_value(s: str) -> float:
    """
    Parse a SPICE component value string and return a float.
    Raises ValueError if the string cannot be parsed.
    """
    s = s.strip()
    for pattern, multiplier in _SUFFIXES:
        if pattern.search(s):
            numeric = pattern.sub('', s)
            return float(numeric) * multiplier
    # No suffix — try plain float
    return float(s)


def value_to_python(raw: str) -> str:
    """
    Return a Python float literal string for a SPICE value.
    e.g. "10k" → "10e3", "1n" → "1e-9"
    """
    return repr(parse_value(raw))
