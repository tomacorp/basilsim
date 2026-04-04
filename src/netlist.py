"""
netlist.py  –  Parse a SPICE .net file into a Netlist dataclass.

Supported element types
-----------------------
R   resistor          Rxxx  n1 n2  value
C   capacitor         Cxxx  n1 n2  value
L   inductor          Lxxx  n1 n2  value
V   voltage source    Vxxx  n+ n-  [DC d] [AC a]
Q   BJT               Qxxx  nc nb ne  model_name
X   subcircuit inst.  Xxxx  n1 n2 ...  subckt_name  [key=val ...]

Parametric values
-----------------
Component values of the form {PARAM} are resolved using .param statements.
.param values may themselves be SPICE expressions referencing other params,
e.g.:  .param RMID2 {10.002k-RMID1}
Dependencies are resolved iteratively until all params are numeric.

All other element types are silently ignored.

Output nodes are all user-labelled nodes (i.e. not matching N\\d+) other
than '0' (ground) and the VIN node.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from src.value_parser import parse_value

# Nodes generated automatically by LTspice look like N001, N002, …
_AUTO_NODE = re.compile(r'^N\d+$', re.IGNORECASE)

# Detects a braced expression: {anything}
_BRACED = re.compile(r'^\{(.+)\}$')


@dataclass
class SliderSpec:
    param: str       # name as written in *.step (original case)
    min_val: float
    max_val: float


@dataclass
class Component:
    type: str                    # 'R', 'C', 'L', 'V', 'Q', 'X'
    name: str                    # e.g. 'R1', 'Q2', 'X1'
    nodes: list[str]             # in SPICE pin order
    value: float | None          # parsed numeric value, or None
    raw_value: str               # original string, e.g. "10k" or "{RMID1}"
    params: dict[str, object]    # extra: {'model': 'NPN'} or {'Aol': 1e5, …}


@dataclass
class Netlist:
    components: list[Component]
    nodes: set[str]                          # all nodes except '0'
    vin_node: str                            # node named 'VIN' (case-insensitive)
    output_nodes: list[str]                  # user-labelled nodes excluding VIN and 0
    ground: str = '0'
    params: dict[str, float] = field(default_factory=dict)       # resolved .param floats
    param_exprs: dict[str, str] = field(default_factory=dict)    # name → Python expr
    param_order: list[str] = field(default_factory=list)         # dependency order
    sliders: list[SliderSpec] = field(default_factory=list)      # *.step sliders


# ── SPICE expression evaluator ────────────────────────────────────────────────

# Ordered suffix replacements for use inside expressions.
# Longer suffixes must come before single-character ones that share a letter.
_EXPR_SUFFIXES = [
    (re.compile(r'(\d+\.?\d*)[Tt](?![a-zA-Z])'),          1e12),
    (re.compile(r'(\d+\.?\d*)[Mm]eg', re.I),              1e6),
    (re.compile(r'(\d+\.?\d*)[Gg](?![a-zA-Z])'),          1e9),
    (re.compile(r'(\d+\.?\d*)[Kk](?![a-zA-Z])'),          1e3),
    (re.compile(r'(\d+\.?\d*)m(?![a-zA-Z])'),              1e-3),
    (re.compile(r'(\d+\.?\d*)[Uu\u00b5\u03bc](?![a-zA-Z])'), 1e-6),
    (re.compile(r'(\d+\.?\d*)[Nn](?![a-zA-Z])'),          1e-9),
    (re.compile(r'(\d+\.?\d*)[Pp](?![a-zA-Z])'),          1e-12),
    (re.compile(r'(\d+\.?\d*)[Ff](?![a-zA-Z])'),          1e-15),
]


def raw_to_py_expr(raw: str, param_names: set[str]) -> str:
    """
    Convert a raw SPICE .param value string to a Python expression string.

    - Outer braces are stripped.
    - SPICE suffixes (k, Meg, u, n, p, f …) are replaced with float literals.
    - Parameter name references are lowercased but NOT substituted with values,
      so the result is a Python expression in terms of variable names.

    Examples
    --------
    raw_to_py_expr('9k', {'RBASS1'})          → '9000.0'
    raw_to_py_expr('{10.002k-RBASS1}', ...)   → '10002.0-rbass1'
    raw_to_py_expr('{RBASS1}', {'RBASS1'})    → 'rbass1'
    """
    expr = raw.strip()
    m = _BRACED.match(expr)
    if m:
        expr = m.group(1).strip()

    # Replace SPICE suffixes with float literals
    for pattern, mult in _EXPR_SUFFIXES:
        expr = pattern.sub(
            lambda mo, f=mult: str(float(mo.group(1)) * f), expr
        )

    # Lowercase parameter name references (longest first to avoid partial matches)
    for name in sorted(param_names, key=len, reverse=True):
        expr = re.sub(
            r'(?<![a-zA-Z_])' + re.escape(name) + r'(?![a-zA-Z_0-9])',
            name.lower(),
            expr,
            flags=re.IGNORECASE,
        )

    return expr


def _eval_spice_expr(expr: str, params: dict[str, float]) -> float:
    """
    Evaluate a SPICE arithmetic expression to a float.

    Handles:
      - SPICE value suffixes within numeric literals (10.002k → 10002.0)
      - References to already-resolved parameter names
      - Standard arithmetic operators +  -  *  /  ()
    """
    # Strip outer braces if present
    expr = expr.strip()
    m = _BRACED.match(expr)
    if m:
        expr = m.group(1).strip()

    # Replace SPICE suffixes in numeric literals (longest suffix patterns first)
    for pattern, mult in _EXPR_SUFFIXES:
        expr = pattern.sub(lambda mo, f=mult: str(float(mo.group(1)) * f), expr)

    # Substitute parameter names (longest names first to avoid partial matches)
    for name in sorted(params, key=len, reverse=True):
        expr = re.sub(
            r'(?<![a-zA-Z_])' + re.escape(name) + r'(?![a-zA-Z_0-9])',
            str(params[name]),
            expr,
            flags=re.IGNORECASE,
        )

    return float(eval(expr, {'__builtins__': {}}))  # noqa: S307


def _resolve_params(raw_params: dict[str, str]) -> tuple[dict[str, float], list[str]]:
    """
    Resolve all .param declarations to float values.

    Returns (resolved_dict, order) where order is the list of param names in
    the order they were successfully resolved (dependency order).

    Iterates until all params are resolved or no further progress can be made
    (which indicates a circular or undefined dependency).
    """
    resolved: dict[str, float] = {}
    unresolved = dict(raw_params)
    order: list[str] = []

    for _ in range(len(unresolved) + 1):
        if not unresolved:
            break
        progress = False
        for name, raw in list(unresolved.items()):
            try:
                resolved[name] = _eval_spice_expr(raw, resolved)
                del unresolved[name]
                order.append(name)
                progress = True
            except Exception:
                continue  # dependency not yet available
        if not progress:
            raise ValueError(
                f"Cannot resolve .param values — possible undefined or circular "
                f"dependency: {list(unresolved.keys())}"
            )

    return resolved, order


# ── file helpers ──────────────────────────────────────────────────────────────

def _is_user_node(node: str) -> bool:
    return not _AUTO_NODE.match(node) and node != '0'


def _split_params(tokens: list[str]) -> dict[str, object]:
    """Parse 'KEY=VALUE' tokens into a dict with numeric values where possible."""
    result: dict[str, object] = {}
    for tok in tokens:
        if '=' in tok:
            k, _, v = tok.partition('=')
            try:
                result[k.strip()] = parse_value(v.strip())
            except ValueError:
                result[k.strip()] = v.strip()
    return result


def _continuation_lines(raw: str) -> list[str]:
    """
    Join SPICE continuation lines (lines starting with '+') into logical lines.
    """
    logical: list[str] = []
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith('*'):
            continue
        if stripped.startswith('+') and logical:
            logical[-1] = logical[-1] + ' ' + stripped[1:].strip()
        else:
            logical.append(stripped)
    return logical


def _read_netlist_file(path: str) -> str:
    """
    Read a SPICE .net file regardless of encoding.

    LTspice on Windows/Mac writes .net files as UTF-16 LE without a BOM
    (each ASCII character occupies two bytes, second byte 0x00).
    If the file does not have a UTF-16 BOM and its second byte is 0x00,
    we decode as UTF-16 LE; otherwise we fall back to UTF-8 / latin-1.

    After decoding, the Greek micro sign (µ U+00B5) and the Greek letter
    mu (μ U+03BC) are both replaced with 'u' so that SPICE values like
    '4.7µF' parse correctly.
    """
    raw_bytes = open(path, 'rb').read()

    if len(raw_bytes) >= 2 and raw_bytes[1] == 0x00 and raw_bytes[0] != 0xFF:
        text = raw_bytes.decode('utf-16-le', errors='replace')
    elif raw_bytes[:2] in (b'\xff\xfe', b'\xfe\xff'):
        text = raw_bytes.decode('utf-16', errors='replace')
    else:
        try:
            text = raw_bytes.decode('utf-8')
        except UnicodeDecodeError:
            text = raw_bytes.decode('latin-1')

    text = text.replace('\u00b5', 'u').replace('\u03bc', 'u')
    return text


# ── parser ────────────────────────────────────────────────────────────────────

# Regex for commented-out *.step param statements (slider definitions)
_STEP_RE = re.compile(
    r'^\s*\*\s*\.step\s+param\s+(\w+)\s+(\S+)\s+(\S+)',
    re.IGNORECASE | re.MULTILINE,
)


def parse_netlist(path: str) -> Netlist:
    """Parse a SPICE .net file and return a Netlist."""
    raw = _read_netlist_file(path)

    # ── Collect *.step param slider definitions (scanned before comment strip) ──
    sliders: list[SliderSpec] = []
    for m in _STEP_RE.finditer(raw):
        try:
            sliders.append(SliderSpec(
                param=m.group(1),
                min_val=parse_value(m.group(2)),
                max_val=parse_value(m.group(3)),
            ))
        except ValueError:
            pass

    lines = _continuation_lines(raw)

    # ── Pass 1: collect .param declarations ──────────────────────────────
    raw_params: dict[str, str] = {}
    for line in lines:
        line = line.split(';')[0].strip()
        if line.upper().startswith('.PARAM'):
            parts = line.split(None, 2)   # ['.param', 'NAME', 'VALUE']
            if len(parts) == 3:
                raw_params[parts[1]] = parts[2].strip()
            elif len(parts) == 2 and '=' in parts[1]:
                # .param NAME=VALUE form
                k, _, v = parts[1].partition('=')
                raw_params[k.strip()] = v.strip()

    # Resolve all params to floats; build Python-expression map
    params: dict[str, float] = {}
    param_order: list[str] = []
    param_exprs: dict[str, str] = {}
    if raw_params:
        try:
            params, param_order = _resolve_params(raw_params)
            param_names = set(raw_params.keys())
            for name in param_order:
                param_exprs[name] = raw_to_py_expr(raw_params[name], param_names)
                print(f"      .param {name} = {params[name]}")
        except ValueError as exc:
            print(f"  [warn] {exc}")

    # ── Pass 2: parse components ──────────────────────────────────────────
    components: list[Component] = []
    all_nodes: set[str] = set()

    def resolve_val(raw: str) -> tuple[float | None, str]:
        """Return (float_value, display_string) for a component value field."""
        m = _BRACED.match(raw.strip())
        if m:
            inner = m.group(1).strip()
            # Simple param reference: {NAME}
            for name, fval in params.items():
                if inner.upper() == name.upper():
                    return fval, f'{{{name}}}={fval:g}'
            # Expression: try to evaluate
            try:
                fval = _eval_spice_expr(inner, params)
                return fval, f'{{{inner}}}={fval:g}'
            except Exception:
                return None, raw
        else:
            try:
                return parse_value(raw), raw
            except ValueError:
                return None, raw

    for line in lines:
        line = line.split(';')[0].strip()
        if not line:
            continue

        first = line[0].upper()

        # ── Resistor ──────────────────────────────────────────────────────
        if first == 'R':
            parts = line.split()
            if len(parts) < 4:
                continue
            name, n1, n2, raw = parts[0], parts[1], parts[2], parts[3]
            v, display = resolve_val(raw)
            components.append(Component('R', name.upper(), [n1, n2], v, display, {}))
            all_nodes.update([n1, n2])

        # ── Capacitor ─────────────────────────────────────────────────────
        elif first == 'C':
            parts = line.split()
            if len(parts) < 4:
                continue
            name, n1, n2, raw = parts[0], parts[1], parts[2], parts[3]
            v, display = resolve_val(raw)
            # Capture model params e.g. Rser=0.1 (ESR) that prevent combination
            extra = _split_params(parts[4:])
            components.append(Component('C', name.upper(), [n1, n2], v, display, extra))
            all_nodes.update([n1, n2])

        # ── Inductor ──────────────────────────────────────────────────────
        elif first == 'L':
            parts = line.split()
            if len(parts) < 4:
                continue
            name, n1, n2, raw = parts[0], parts[1], parts[2], parts[3]
            v, display = resolve_val(raw)
            # Capture model params e.g. Rser=0.1, Cpar=10p that prevent combination
            extra = _split_params(parts[4:])
            components.append(Component('L', name.upper(), [n1, n2], v, display, extra))
            all_nodes.update([n1, n2])

        # ── Voltage source ────────────────────────────────────────────────
        elif first == 'V':
            parts = line.split()
            if len(parts) < 3:
                continue
            name, np_, nm = parts[0], parts[1], parts[2]
            ac_val = 1.0
            for i, tok in enumerate(parts[3:], 3):
                if tok.upper() == 'AC' and i + 1 < len(parts):
                    try:
                        ac_val = parse_value(parts[i + 1])
                    except ValueError:
                        pass
                    break
            components.append(Component('V', name.upper(), [np_, nm],
                                        ac_val, str(ac_val), {}))
            all_nodes.update([np_, nm])

        # ── BJT ───────────────────────────────────────────────────────────
        elif first == 'Q':
            parts = line.split()
            if len(parts) < 5:
                continue
            name = parts[0]
            nc, nb, ne, model = parts[1], parts[2], parts[3], parts[4]
            components.append(Component('Q', name.upper(), [nc, nb, ne],
                                        None, '', {'model': model}))
            all_nodes.update([nc, nb, ne])

        # ── Subcircuit instance ───────────────────────────────────────────
        elif first == 'X':
            parts = line.split()
            if len(parts) < 3:
                continue
            name = parts[0]
            param_tokens = [t for t in parts[1:] if '=' in t]
            non_param    = [t for t in parts[1:] if '=' not in t]
            subckt_name  = non_param[-1]
            nodes        = non_param[:-1]
            xparams      = _split_params(param_tokens)
            xparams['subckt'] = subckt_name
            components.append(Component('X', name.upper(), nodes,
                                        None, '', xparams))
            all_nodes.update(nodes)

    # Remove ground from node set
    all_nodes.discard('0')

    # Find VIN node (case-insensitive)
    vin_node = ''
    for n in all_nodes:
        if n.upper() == 'VIN':
            vin_node = n
            break

    # Output nodes: user-labelled, not VIN, not ground
    output_nodes = sorted(
        n for n in all_nodes
        if _is_user_node(n) and n.upper() != 'VIN'
    )

    return Netlist(
        components=components,
        nodes=all_nodes,
        vin_node=vin_node,
        output_nodes=output_nodes,
        params=params,
        param_exprs=param_exprs,
        param_order=param_order,
        sliders=sliders,
    )
