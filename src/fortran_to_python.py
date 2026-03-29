"""
fortran_to_python.py  –  Translate a Maxima fortran() expression to Python.

Maxima's fortran() output is Fortran 77 arithmetic:
  - Continuation already handled by maxima_runner._join_fortran()
  - ** for exponentiation (same as Python)
  - Standard arithmetic operators +  -  *  /
  - Variable names like r1, c1, s, beta_q1 are valid Python identifiers
  - May contain function calls: sqrt, exp, log, abs, sin, cos, etc.

The only transforms needed:
  1. Prefix known math functions with 'np.'
  2. Strip any remaining Fortran artefacts (trailing spaces, etc.)
"""

from __future__ import annotations

import re

# Math functions that need a numpy prefix
_MATH_FUNCS = (
    'sqrt', 'exp', 'log', 'log10', 'abs',
    'sin', 'cos', 'tan', 'asin', 'acos', 'atan', 'atan2',
    'sinh', 'cosh', 'tanh',
)

_FUNC_RE = re.compile(
    r'\b(' + '|'.join(re.escape(f) for f in _MATH_FUNCS) + r')\s*\(',
)

# Maxima outputs %pi for π; replace with np.pi
_PI_RE = re.compile(r'%pi\b')

# Maxima may output %i for imaginary unit; replace with 1j
_I_RE = re.compile(r'%i\b')


def translate(fortran_expr: str) -> str:
    """
    Convert a Fortran arithmetic expression string to a Python/NumPy string.
    """
    expr = fortran_expr.strip()

    # Replace Maxima constants
    expr = _PI_RE.sub('np.pi', expr)
    expr = _I_RE.sub('1j', expr)

    # Prefix math functions with np.
    expr = _FUNC_RE.sub(lambda m: f'np.{m.group(1)}(', expr)

    # Remove any stray Fortran continuation markers that slipped through
    expr = expr.replace('     &', '').replace('\n', '')

    # Collapse multiple spaces
    expr = re.sub(r'  +', ' ', expr)

    return expr.strip()
