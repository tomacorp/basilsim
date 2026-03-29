"""
mna.py  –  Build the MNA equation system as strings for Maxima.

Returns
-------
equations : list[str]
    Each entry is a Maxima expression equal to zero, e.g.
    "(V_N001 - V_N002)/r1 + s*c2*V_N001"
unknowns : list[str]
    Maxima variable names to solve for, e.g. ['V_N001', 'V_N002', 'I_VIN']

Conventions
-----------
- Node voltage symbols: 'V_' + node name,  e.g. V_N001, V_VIN, V_OUT
- Ground (node '0') is always 0 — references are replaced with '0'
- VIN is treated as a free Maxima symbol; the input-source constraint
  sets V_VIN = VIN.  After solving, divide output node by VIN to get H(s).
- All Maxima symbol names are lower-case (Maxima is case-insensitive but
  conventionally lower-case).
- 's' is the Laplace frequency variable.
"""

from __future__ import annotations

from collections import defaultdict

from src.netlist import Netlist, Component

# ── symbol naming ─────────────────────────────────────────────────────────────

def _vname(node: str) -> str:
    """Maxima symbol for a node voltage."""
    if node == '0':
        return '0'
    return f'v_{node.lower()}'


def _param(component_name: str, param: str) -> str:
    """Maxima symbol for a per-instance parameter."""
    return f'{param.lower()}_{component_name.lower()}'


# ── equation accumulator ──────────────────────────────────────────────────────

class _KCL:
    """Accumulates KCL terms for each node as strings."""

    def __init__(self):
        self._terms: dict[str, list[str]] = defaultdict(list)

    def add(self, node: str, term: str) -> None:
        """Add a term (leaving the node) to node's KCL equation."""
        if node != '0':
            self._terms[node].append(term)

    def equations(self, nodes: set[str]) -> list[str]:
        """Return one equation string per node (sum of terms = 0)."""
        eqs = []
        for node in sorted(nodes):
            terms = self._terms.get(node, [])
            if terms:
                eqs.append(' + '.join(terms))
            else:
                eqs.append('0')
        return eqs


# ── component stamps ──────────────────────────────────────────────────────────

def _stamp_R(kcl: _KCL, comp: Component) -> None:
    n1, n2 = comp.nodes[0], comp.nodes[1]
    sym = comp.name.lower()
    v1, v2 = _vname(n1), _vname(n2)
    diff = f'({v1} - {v2})' if v2 != '0' else v1
    rdiff = f'({v2} - {v1})' if v1 != '0' else v2
    kcl.add(n1, f'{diff}/{sym}')
    kcl.add(n2, f'{rdiff}/{sym}')


def _stamp_C(kcl: _KCL, comp: Component) -> None:
    n1, n2 = comp.nodes[0], comp.nodes[1]
    sym = comp.name.lower()
    v1, v2 = _vname(n1), _vname(n2)
    diff = f'({v1} - {v2})' if v2 != '0' else v1
    rdiff = f'({v2} - {v1})' if v1 != '0' else v2
    kcl.add(n1, f's*{sym}*{diff}')
    kcl.add(n2, f's*{sym}*{rdiff}')


def _stamp_L(kcl: _KCL, comp: Component) -> None:
    n1, n2 = comp.nodes[0], comp.nodes[1]
    sym = comp.name.lower()
    v1, v2 = _vname(n1), _vname(n2)
    diff = f'({v1} - {v2})' if v2 != '0' else v1
    rdiff = f'({v2} - {v1})' if v1 != '0' else v2
    kcl.add(n1, f'{diff}/(s*{sym})')
    kcl.add(n2, f'{rdiff}/(s*{sym})')


def _stamp_V(kcl: _KCL, comp: Component,
             extra_eqs: list[str], extra_unknowns: list[str]) -> None:
    """
    Voltage source stamp.
    Adds I_Vxxx as an extra unknown.
    KCL at n+: current I enters node  →  term is -I_V (current *leaving* n+)
    KCL at n-: current I leaves node  →  term is +I_V
    Constraint: V_n+ - V_n- = VIN  (symbolic, solved by Maxima)
    """
    np_, nm = comp.nodes[0], comp.nodes[1]
    i_sym = f'i_{comp.name.lower()}'
    extra_unknowns.append(i_sym)

    # Convention: I_V is defined as current flowing from n- to n+ inside source
    # (i.e. it enters n+).  Leaving n+ = -I_V; leaving n- = +I_V.
    kcl.add(np_, f'-{i_sym}')
    kcl.add(nm,  f'+{i_sym}')

    # Constraint: V_n+ - V_n- = VIN
    vp = _vname(np_)
    vm = _vname(nm) if nm != '0' else '0'
    if vm == '0':
        extra_eqs.append(f'{vp} - vin')
    else:
        extra_eqs.append(f'{vp} - {vm} - vin')


def _stamp_Q(kcl: _KCL, comp: Component) -> None:
    """
    NPN BJT small-signal stamp.
    Model: IC = Beta * IB,  rpi between B and E.
    Nodes order: nc (collector), nb (base), ne (emitter)
    """
    nc, nb, ne = comp.nodes[0], comp.nodes[1], comp.nodes[2]
    beta = _param(comp.name, 'beta')
    rpi  = _param(comp.name, 'rpi')
    vb, ve = _vname(nb), _vname(ne)

    # Vbe = VB - VE
    if ve == '0':
        vbe = vb
    else:
        vbe = f'({vb} - {ve})'

    # KCL at base:     +Vbe/rpi  (IB leaves base)
    kcl.add(nb, f'{vbe}/{rpi}')

    # KCL at collector: +Beta*Vbe/rpi  (IC leaves collector)
    kcl.add(nc, f'{beta}*{vbe}/{rpi}')

    # KCL at emitter:  -(1+Beta)*Vbe/rpi  (IE enters emitter, so -(IE) leaves)
    kcl.add(ne, f'-(1+{beta})*{vbe}/{rpi}')


def _stamp_opamp(kcl: _KCL, comp: Component,
                 extra_eqs: list[str], extra_unknowns: list[str]) -> None:
    """
    Ideal opamp stamp (nullor model — infinite gain, no rolloff, no symbols).

    Pins (SpiceOrder): 1=inv_in, 2=noninv_in, 3=out

    Two additions to the MNA system:
      1. Constraint equation:  V_noninv - V_inv = 0  (virtual short)
      2. Extra unknown I_out (output drive current); KCL at OUT gets +I_out
    """
    if len(comp.nodes) < 3:
        raise ValueError(f"{comp.name}: opamp needs 3 nodes, got {comp.nodes}")
    n_inv, n_noninv, n_out = comp.nodes[0], comp.nodes[1], comp.nodes[2]

    v_inv    = _vname(n_inv)
    v_noninv = _vname(n_noninv)
    i_out    = f'i_out_{comp.name.lower()}'

    extra_unknowns.append(i_out)

    # Output node: drive current enters the circuit from the opamp output
    kcl.add(n_out, f'-{i_out}')

    # Virtual short: V_noninv = V_inv
    if v_inv == '0':
        extra_eqs.append(f'{v_noninv}')
    elif v_noninv == '0':
        extra_eqs.append(f'{v_inv}')
    else:
        extra_eqs.append(f'{v_noninv} - {v_inv}')


# ── public interface ──────────────────────────────────────────────────────────

def build_mna(netlist: Netlist) -> tuple[list[str], list[str]]:
    """
    Build the MNA system.

    Returns
    -------
    equations : list[str]
        One Maxima expression (= 0) per equation.
    unknowns : list[str]
        Maxima variable names to solve for.
    """
    kcl = _KCL()
    extra_eqs: list[str] = []
    extra_unknowns: list[str] = []

    for comp in netlist.components:
        t = comp.type
        if t == 'R':
            _stamp_R(kcl, comp)
        elif t == 'C':
            _stamp_C(kcl, comp)
        elif t == 'L':
            _stamp_L(kcl, comp)
        elif t == 'V':
            _stamp_V(kcl, comp, extra_eqs, extra_unknowns)
        elif t == 'Q':
            _stamp_Q(kcl, comp)
        elif t == 'X':
            subckt = comp.params.get('subckt', '').lower()
            if subckt == 'opamp':
                _stamp_opamp(kcl, comp, extra_eqs, extra_unknowns)
            # Other subcircuits silently ignored for now

    # Build unknowns list: one per non-ground node
    node_unknowns = [_vname(n) for n in sorted(netlist.nodes)]
    all_unknowns = node_unknowns + extra_unknowns

    # Build equations list: KCL per node + extra constraints
    node_equations = kcl.equations(netlist.nodes)
    all_equations = node_equations + extra_eqs

    return all_equations, all_unknowns
