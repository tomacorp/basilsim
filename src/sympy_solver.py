"""
sympy_solver.py  –  Symbolic solve using SymPy (alternative to Maxima).

Takes the same MNA equation strings and unknowns list as the Maxima pipeline
and returns the same {node: python_expression_string} dict, so codegen.py
needs no changes.

SymPy expressions are converted to NumPy-compatible Python strings via
sympy.printing.pycode(), so the output goes directly to codegen without
passing through fortran_to_python.
"""

from __future__ import annotations

try:
    import sympy as sp
    from sympy.printing.pycode import pycode
except ImportError:
    raise ImportError(
        "SymPy not installed.  Run:  pip install sympy"
    )

from src.netlist import Netlist
from src.maxima_runner import _collect_symbols
from src.mna import _vname


def solve_with_sympy(
    equations: list[str],
    unknowns: list[str],
    output_nodes: list[str],
    netlist: Netlist,
) -> dict[str, str]:
    """
    Solve the MNA system symbolically with SymPy.
    Returns {node_name: python_expression_string}.
    """
    # ── Build symbol namespace ────────────────────────────────────────────
    # Component symbols (r1, c1, beta_q1, rpi_q1, …) + node unknowns
    sym_names = _collect_symbols(netlist) + unknowns
    # Deduplicate while preserving order
    seen: set[str] = set()
    unique_names: list[str] = []
    for n in sym_names:
        if n not in seen:
            seen.add(n)
            unique_names.append(n)

    namespace: dict[str, sp.Symbol] = {
        name: sp.Symbol(name) for name in unique_names
    }

    # ── Parse equation strings into SymPy expressions ────────────────────
    # The strings are already valid Python arithmetic so eval() works
    # directly once all symbols are in scope.
    sp_equations: list[sp.Expr] = []
    for eq_str in equations:
        try:
            expr = eval(eq_str, {'__builtins__': {}}, namespace)  # noqa: S307
            sp_equations.append(expr)
        except Exception as exc:
            raise ValueError(
                f"Could not parse MNA equation as SymPy expression.\n"
                f"  Equation : {eq_str}\n"
                f"  Error    : {exc}"
            )

    # ── Solve ─────────────────────────────────────────────────────────────
    sp_unknowns = [namespace[u] for u in unknowns]

    # linsolve() expects expressions implicitly equal to zero
    solution = sp.linsolve(sp_equations, sp_unknowns)

    if not solution:
        raise RuntimeError(
            "SymPy linsolve() returned no solution.  "
            "Check that the circuit is well-formed and the MNA system is consistent."
        )

    # linsolve returns a FiniteSet containing one tuple of solutions
    sol_tuple = next(iter(solution))
    sol_dict: dict[sp.Symbol, sp.Expr] = dict(zip(sp_unknowns, sol_tuple))

    # ── Extract transfer functions ────────────────────────────────────────
    vin_sym = namespace['vin']
    results: dict[str, str] = {}

    for node in output_nodes:
        vsym_name = _vname(node)
        vsym = namespace.get(vsym_name)
        if vsym is None:
            print(f"  [warn] symbol '{vsym_name}' not found for node '{node}' — skipping")
            continue

        node_expr = sol_dict.get(vsym, sp.Integer(0))

        # Divide by vin to get H(s) = Vout/Vin
        tf = sp.cancel(node_expr / vin_sym)

        py_str = pycode(tf)
        results[node] = py_str

    # Input impedances: Z_Vxxx = vin / i_vxxx
    for comp in netlist.components:
        if comp.type == 'V':
            i_sym_name = f'i_{comp.name.lower()}'
            i_sym = namespace.get(i_sym_name)
            if i_sym is None:
                continue
            i_expr = sol_dict.get(i_sym)
            if i_expr is None:
                continue
            z_key = f'Z_{comp.name.upper()}'
            z_expr = sp.cancel(vin_sym / i_expr)
            results[z_key] = pycode(z_expr)

    return results
