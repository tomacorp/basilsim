"""
simplify.py  –  Series/parallel R, C, L reduction for the symbolic solver.

Combination rules
-----------------
R  series  : R_eq = R1 + R2
R  parallel: R_eq = R1*R2 / (R1+R2)
C  series  : C_eq = C1*C2 / (C1+C2)
C  parallel: C_eq = C1 + C2
L  series  : L_eq = L1 + L2
L  parallel: L_eq = L1*L2 / (L1+L2)

Constraints
-----------
- A component is skipped if it carries non-internal model params (e.g. Rser,
  Cpar on an inductor, or Rser on a capacitor).  Internal params used by this
  module have names starting with '_'.
- A node is protected (never eliminated) if it is the ground, VIN, or any
  user-labelled output node.
- Simplification is repeated until no further pairs can be combined.

The returned Netlist uses fresh component names (RCOMB1, CCOMB2, …).  Each
combined component stores a '_combination_expr' in its params — a Python
expression in terms of the original variable names — so that codegen.py can
emit a correct derived-value line without hard-coding the numeric result.
"""

from __future__ import annotations

from src.netlist import Netlist, Component


# ── combination arithmetic ────────────────────────────────────────────────────

def combine_series(val1: float, val2: float, typ: str) -> float:
    """Numeric equivalent value of two same-type components in series."""
    if typ in ('R', 'L'):
        return val1 + val2
    else:  # C: series capacitors → C1*C2/(C1+C2)
        return val1 * val2 / (val1 + val2)


def combine_parallel(val1: float, val2: float, typ: str) -> float:
    """Numeric equivalent value of two same-type components in parallel."""
    if typ == 'C':
        return val1 + val2
    else:  # R, L: parallel → R1*R2/(R1+R2)
        return val1 * val2 / (val1 + val2)


# ── Python expression builders ────────────────────────────────────────────────

def _series_py(a_ex: str, b_ex: str, typ: str) -> str:
    if typ in ('R', 'L'):
        return f'({a_ex}) + ({b_ex})'
    else:  # C
        return f'({a_ex}) * ({b_ex}) / (({a_ex}) + ({b_ex}))'


def _parallel_py(a_ex: str, b_ex: str, typ: str) -> str:
    if typ == 'C':
        return f'({a_ex}) + ({b_ex})'
    else:  # R, L
        return f'({a_ex}) * ({b_ex}) / (({a_ex}) + ({b_ex}))'


# ── eligibility check ─────────────────────────────────────────────────────────

def _can_combine(comp: Component) -> bool:
    """
    Return True when this component may participate in a simplification.

    Skipped cases:
    - Not an R, C, or L.
    - Value unknown (None).
    - Has model parameters (Rser, Cpar, …) that modify ideal behaviour.
      Internal params used by this module start with '_' and are allowed.
    """
    if comp.type not in ('R', 'C', 'L'):
        return False
    if comp.value is None:
        return False
    if comp.params and any(not k.startswith('_') for k in comp.params):
        return False
    return True


def _base_expr(comp: Component) -> str:
    """Python expression for this component in terms of original variable names."""
    return comp.params.get('_base_expr', comp.name.lower())


# ── combined component factory ────────────────────────────────────────────────

def _make_combined(
    a: Component,
    b: Component,
    nodes: list[str],
    kind: str,                    # 'S' = series, 'P' = parallel
    comb_count: dict[str, int],
) -> Component:
    """Create a combined component that replaces a and b."""
    typ = a.type
    comb_count[typ] = comb_count.get(typ, 0) + 1
    name = f'{typ}COMB{comb_count[typ]}'

    a_ex = _base_expr(a)
    b_ex = _base_expr(b)

    if kind == 'S':
        expr    = _series_py(a_ex, b_ex, typ)
        new_val = combine_series(a.value, b.value, typ)
        raw     = f'{a.name}+{b.name}'
    else:
        expr    = _parallel_py(a_ex, b_ex, typ)
        new_val = combine_parallel(a.value, b.value, typ)
        raw     = f'{a.name}||{b.name}'

    return Component(
        type=typ,
        name=name,
        nodes=nodes,
        value=new_val,
        raw_value=raw,
        params={
            '_base_expr':         expr,
            '_combination_expr':  expr,
            '_combination_kind':  'series' if kind == 'S' else 'parallel',
            '_components':        [a.name, b.name],
        },
    )


# ── public entry point ────────────────────────────────────────────────────────

def simplify_for_solver(netlist: Netlist) -> Netlist:
    """
    Return a new Netlist with series/parallel R, C, L pairs combined.
    The original Netlist is not modified.

    Each combined component carries '_combination_expr' in its params — a
    Python expression (using original lower-case variable names) from which
    codegen.py generates the derived-value line.
    """
    protected = {netlist.ground, netlist.vin_node} | set(netlist.output_nodes)
    components = list(netlist.components)
    comb_count: dict[str, int] = {}

    changed = True
    while changed:
        changed = False

        # ── build node → [index] map for ALL components ───────────────────
        # (non-RCL components at a node prevent elimination of that node)
        node_map: dict[str, list[int]] = {}
        for i, comp in enumerate(components):
            for n in comp.nodes:
                node_map.setdefault(n, []).append(i)

        # ── series pass ───────────────────────────────────────────────────
        # A node can be eliminated if it is unprotected and connects exactly
        # two components of the same combinable type.
        for node, idxs in node_map.items():
            if node in protected or len(idxs) != 2:
                continue
            i, j = idxs[0], idxs[1]
            a, b = components[i], components[j]
            if not (_can_combine(a) and _can_combine(b) and a.type == b.type):
                continue

            outer = (
                [n for n in a.nodes if n != node] +
                [n for n in b.nodes if n != node]
            )
            combined = _make_combined(a, b, outer, 'S', comb_count)
            components = [c for k, c in enumerate(components) if k not in (i, j)]
            components.append(combined)
            changed = True
            break

        if changed:
            continue

        # ── parallel pass ─────────────────────────────────────────────────
        # Two components are in parallel when they share the same node pair.
        seen: dict[tuple, int] = {}
        for i, comp in enumerate(components):
            if not _can_combine(comp):
                continue
            key = (comp.type, frozenset(comp.nodes))
            if key in seen:
                j = seen[key]
                a, b = components[j], components[i]
                combined = _make_combined(a, b, list(a.nodes), 'P', comb_count)
                components = [c for k, c in enumerate(components) if k not in (i, j)]
                components.append(combined)
                changed = True
                break
            seen[key] = i

    # ── rebuild node set from surviving components ────────────────────────
    all_nodes: set[str] = set()
    for comp in components:
        all_nodes.update(comp.nodes)
    all_nodes.discard(netlist.ground)

    return Netlist(
        components=components,
        nodes=all_nodes,
        vin_node=netlist.vin_node,
        output_nodes=netlist.output_nodes,
        ground=netlist.ground,
    )
