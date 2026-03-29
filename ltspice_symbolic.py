#!/usr/bin/env python3
"""
ltspice_symbolic.py  –  Symbolic AC analysis of LTspice circuits.

Usage
-----
    python ltspice_symbolic.py  circuit.asc

Output
------
    circuit_analysis.py   (in the same directory as the .asc file)

Pipeline
--------
    .asc  →  PyLTSpice  →  .net  →  netlist parser  →  MNA builder
          →  Maxima (symbolic solve)  →  Fortran→Python translator
          →  PySide6/matplotlib analysis program
"""

from __future__ import annotations

import sys
import os
from pathlib import Path


def _try_pyltspice(asc_path: Path) -> Path:
    """
    Try to use PyLTSpice to export a SPICE netlist from the .asc file.
    Returns the path to the generated .net file.
    Raises RuntimeError if PyLTSpice is unavailable or fails.
    """
    try:
        from PyLTSpice import SimRunner, SpiceEditor
    except ImportError:
        raise RuntimeError("PyLTSpice not installed.")

    net_path = asc_path.with_suffix('.net')
    try:
        runner = SimRunner(output_folder=str(asc_path.parent))
        editor = SpiceEditor(str(asc_path))
        editor.write_netlist(str(net_path))
        if not net_path.exists():
            raise RuntimeError("PyLTSpice did not produce a .net file.")
        return net_path
    except Exception as exc:
        raise RuntimeError(f"PyLTSpice failed: {exc}")


def _find_net(asc_path: Path) -> Path:
    """
    Locate or generate the .net SPICE netlist for the given .asc file.
    Tries PyLTSpice first; falls back to looking for a manually exported file.
    """
    net_path = asc_path.with_suffix('.net')

    # Try PyLTSpice
    try:
        return _try_pyltspice(asc_path)
    except RuntimeError as exc:
        print(f"[warn] {exc}")

    # Check for a manually exported .net
    if net_path.exists():
        print(f"[info] Using existing netlist: {net_path}")
        return net_path

    # Give up
    print()
    print("Could not generate a SPICE netlist automatically.")
    print("Please export it manually from LTspice:")
    print("  1. Open the schematic in LTspice.")
    print("  2. Choose View → SPICE Netlist  (or press Ctrl+N).")
    print(f"  3. Save as: {net_path}")
    print("  4. Re-run this script.")
    sys.exit(1)


def main(argv: list[str] | None = None) -> None:
    import argparse

    parser = argparse.ArgumentParser(
        prog='ltspice_symbolic.py',
        description='Symbolic AC analysis of LTspice circuits.',
    )
    parser.add_argument('asc_file', help='LTspice .asc schematic file')
    parser.add_argument(
        '--solver',
        choices=['maxima', 'sympy'],
        default='maxima',
        help='Symbolic solver to use (default: maxima)',
    )
    args = parser.parse_args(argv)

    asc_path = Path(args.asc_file).expanduser().resolve()
    if not asc_path.exists():
        print(f"Error: file not found: {asc_path}")
        sys.exit(1)
    if asc_path.suffix.lower() != '.asc':
        print(f"Error: expected a .asc file, got: {asc_path.name}")
        sys.exit(1)

    # ── Step 1: get netlist ───────────────────────────────────────────────
    print(f"[1/5] Locating SPICE netlist for {asc_path.name} …")
    net_path = _find_net(asc_path)
    print(f"      {net_path}")

    # ── Step 2: parse netlist ─────────────────────────────────────────────
    print("[2/5] Parsing netlist …")
    from src.netlist import parse_netlist
    netlist = parse_netlist(str(net_path))

    if not netlist.vin_node:
        print("Error: no node named 'VIN' found in the netlist.")
        print("       Label your input node VIN in LTspice and re-export.")
        sys.exit(1)

    if not netlist.output_nodes:
        print("Error: no user-labelled output nodes found.")
        print("       Add net labels to your output nodes in LTspice and re-export.")
        sys.exit(1)

    print(f"      Nodes       : {sorted(netlist.nodes)}")
    print(f"      Input node  : {netlist.vin_node}")
    print(f"      Output nodes: {netlist.output_nodes}")
    print(f"      Components  : {len(netlist.components)}")

    # ── Step 2.5: simplify circuit for solver ────────────────────────────
    from src.simplify import simplify_for_solver
    simplified = simplify_for_solver(netlist)
    n_orig = sum(1 for c in netlist.components     if c.type in ('R', 'C', 'L'))
    n_simp = sum(1 for c in simplified.components  if c.type in ('R', 'C', 'L'))
    if n_simp < n_orig:
        print(f"      Simplified {n_orig} → {n_simp} R/C/L components "
              f"({n_orig - n_simp} combined):")
        for comp in simplified.components:
            if '_combination_expr' in comp.params:
                kind = comp.params['_combination_kind']
                orig = ' + '.join(comp.params['_components']) if kind == 'series' \
                       else ' || '.join(comp.params['_components'])
                print(f"        {comp.name} ← {orig} ({kind})")

    # ── Step 3: build MNA ─────────────────────────────────────────────────
    print("[3/5] Building MNA equations …")
    from src.mna import build_mna
    equations, unknowns = build_mna(simplified)
    print(f"      {len(equations)} equations, {len(unknowns)} unknowns")

    # ── Step 4: solve symbolically ────────────────────────────────────────
    transfer_functions: dict[str, str] = {}

    if args.solver == 'sympy':
        print("[4/5] Solving symbolically with SymPy …")
        from src.sympy_solver import solve_with_sympy
        transfer_functions = solve_with_sympy(
            equations, unknowns, simplified.output_nodes, simplified
        )
        if not transfer_functions:
            print("Error: SymPy produced no output.  Check that the circuit is well-formed.")
            sys.exit(1)

    else:
        print("[4/5] Solving symbolically with Maxima …")
        from src.maxima_runner import solve_circuit
        from src.fortran_to_python import translate

        work_dir = str(asc_path.parent)
        raw_tfs = solve_circuit(equations, unknowns, simplified.output_nodes,
                                simplified, work_dir=work_dir)
        if not raw_tfs:
            print("Error: Maxima produced no output.  Check the Maxima installation")
            print("       and that the circuit is well-formed.")
            sys.exit(1)
        transfer_functions = {node: translate(expr) for node, expr in raw_tfs.items()}

    for node, py_expr in transfer_functions.items():
        print(f"      H({node}) = {py_expr[:80]}{'…' if len(py_expr) > 80 else ''}")

    # ── Step 5: generate Python program ──────────────────────────────────
    print("[5/5] Generating analysis program …")
    from src.codegen import generate

    out_path = asc_path.with_name(asc_path.stem + '_analysis.py')
    generate(netlist, transfer_functions, out_path, simplified_netlist=simplified)
    print(f"      Written: {out_path}")

    print()
    print("Done.  Run:")
    print(f"    python \"{out_path}\"")


if __name__ == '__main__':
    main()
