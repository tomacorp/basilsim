# ltspice_symbolic

Symbolic AC analysis of LTspice circuits. Takes an LTspice schematic (`.asc`)
and produces a standalone Python application that plots the frequency response
of every labelled output node.

## How it works

```
circuit.asc
    │
    ▼  PyLTSpice  (or manual export from LTspice)
circuit.net   ← SPICE netlist
    │
    ▼  netlist.py   — parse components, nodes, .param values
    ▼  mna.py       — build MNA equation system
    ▼  Maxima or SymPy  — solve symbolically for each transfer function
    ▼  codegen.py   — emit circuit_analysis.py
    │
    ▼
circuit_analysis.py   ← run this to see the plots
```

## Requirements

```bash
pip install requests beautifulsoup4   # for scrape.py
pip install sympy PySide6 matplotlib  # for ltspice_symbolic.py --solver sympy
brew install maxima                   # for --solver maxima (default)
```

PyLTSpice is optional. If it cannot generate the `.net` file automatically
(common on macOS), export it manually from LTspice:

1. Open the schematic in LTspice.
2. Choose **View → SPICE Netlist**.
3. Save as `circuit.net` alongside `circuit.asc`.

## Usage

```bash
# Default: Maxima solver
python ltspice_symbolic.py  circuit.asc

# SymPy solver (no Maxima required)
python ltspice_symbolic.py  circuit.asc --solver sympy

# Run the generated viewer
python circuit_analysis.py
```

The generated `circuit_analysis.py` is written to the same directory as the
`.asc` file.

## Circuit requirements

| Requirement | Detail |
|---|---|
| Input node | Must be labelled **VIN** |
| Output nodes | Any other user-labelled net names (not auto-named `N001`, `N002` …) |
| Opamp model | Use the `opamp` symbol from `.lib opamp.sub` |

## Supported components

| Element | Model |
|---|---|
| Resistor R | Ohm's law |
| Capacitor C | Impedance `1/sC` |
| Inductor L | Impedance `sL` |
| Voltage source V | Input stimulus; node forced to `VIN` |
| BJT Q (NPN) | Small-signal: rπ between B–E, `IC = β · IB` |
| Opamp X | Ideal nullor: `V+ = V−`, output current free |

Parametric component values (e.g. `{RMID2}`) are resolved using `.param`
statements. Expressions such as `.param RMID2 {10.002k-RMID1}` are evaluated
with SPICE suffix notation (`k`, `Meg`, `n`, `u`, etc.).

## Generated viewer

The viewer is a PySide6 application:

- **Left panel** — one checkbox per output node; uncheck to hide a trace.
- **Phase** checkbox — overlays phase in degrees on a right-hand axis.
- **Start / Stop Hz** — frequency sweep range (default 20 Hz – 20 kHz).
- **Plot** button — recomputes and redraws.

Magnitude is plotted in dB on a logarithmic frequency axis.

## Debugging Maxima

When using the Maxima solver, the generated batch script is saved as
`ltmax_input.mac` in the same directory as the `.asc` file. Inspect it to
verify the MNA equations and `linsolve` call that were sent to Maxima.

## File layout

```
ltspice_symbolic.py     entry point
src/
  value_parser.py       SPICE suffix notation → float  ("10k" → 10000)
  netlist.py            .net parser, UTF-16 LE support, .param resolution
  mna.py                MNA stamp builder
  maxima_runner.py      Maxima script generation, subprocess, output parsing
  fortran_to_python.py  Maxima Fortran output → Python/NumPy expression
  sympy_solver.py       SymPy alternative solver
  codegen.py            PySide6/matplotlib application generator
PLAN_ltmax.md           Design plan and MNA stamp derivations
```

## Limitations / future work

- PNP BJT not yet supported.
- BJT rπ is estimated from an assumed 1 mA collector current; no DC
  operating-point solver yet.
- Finite-gain / finite-bandwidth opamp model not yet implemented.
- Component value editing in the UI is not yet implemented.
