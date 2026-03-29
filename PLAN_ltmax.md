# PLAN_ltmax — Symbolic AC Analysis of LTspice Circuits

## Overview

A two-phase pipeline:

1. **Analyser** (`ltspice_symbolic.py`): takes a `.asc` LTspice schematic → produces `<name>_analysis.py`
2. **Generated program** (`<name>_analysis.py`): PySide6 + matplotlib UI that sweeps frequency and plots transfer functions

---

## Pipeline

```
circuit.asc
    │
    ▼ PyLTSpice (SimRunner)   ← fallback: manual export from LTspice
circuit.net  (SPICE netlist)
    │
    ▼ netlist.py
Netlist dataclass  (nodes, components, values)
    │
    ▼ mna.py
List of KCL equation strings for Maxima
    │
    ▼ maxima_runner.py
Maxima subprocess  →  Fortran expression per output node
    │
    ▼ fortran_to_python.py
Python/NumPy expression strings
    │
    ▼ codegen.py
circuit_analysis.py  (PySide6 + matplotlib UI)
```

---

## File Layout

```
ltspice_symbolic.py       # CLI entry point
src/
  value_parser.py         # "10k"→1e4, "1n"→1e-9, "100K"→1e5
  netlist.py              # .net parser → Netlist dataclass
  mna.py                  # MNA stamp builder
  maxima_runner.py        # generate .mac, run Maxima, parse output
  fortran_to_python.py    # Fortran expression → Python/NumPy string
  codegen.py              # write the final analysis Python file
```

---

## `value_parser.py`

Converts SPICE suffix notation to floats:

| Suffix | Multiplier |
|--------|-----------|
| `T` | 1e12 |
| `G` | 1e9 |
| `Meg`, `meg` | 1e6 |
| `k`, `K` | 1e3 |
| `m` | 1e-3 |
| `u`, `µ` | 1e-6 |
| `n` | 1e-9 |
| `p` | 1e-12 |
| `f` | 1e-15 |

---

## `netlist.py`

Parses the `.net` file into a `Netlist` dataclass:

```python
@dataclass
class Component:
    type: str          # 'R','C','L','Q','X','V'
    name: str          # 'R1', 'Q2', 'X1'
    nodes: list[str]   # in SPICE pin order
    value: float|None  # numeric (parsed) or None if symbolic
    raw_value: str     # original string e.g. "10k"
    params: dict       # e.g. {'Aol': 1e5, 'GBW': 1e7} for opamp
                       #      {'model': 'NPN_BJT'} for BJT

@dataclass
class Netlist:
    components: list[Component]
    nodes: set[str]           # all nodes except '0'
    vin_node: str             # node named 'VIN'
    output_nodes: list[str]   # user-labelled nodes, excluding VIN and 0
    ground: str = '0'
```

**Node classification**: auto-named nodes match `N\d+`; user-named nodes (net labels from
LTspice FLAGs) are everything else. Output nodes = user-named nodes − {`0`, `VIN`}.

**PyLTSpice usage**: `SimRunner` to trigger LTspice netlist export. If this fails on macOS,
the code catches the error and prints:
> "PyLTSpice failed — please export the netlist manually from LTspice (Tools → Export Netlist) and re-run."

---

## `mna.py`

Builds the MNA system as a list of equation strings for Maxima.

**Unknowns**: all node voltages (as Maxima symbols `V_N001`, `V_VIN`, etc.) plus `I_VIN`
(current through the input source).

**VIN treatment**: the constraint `V_VIN = VIN` is added, where `VIN` is left as a Maxima
symbol. After solving, `ratsimp(expr / VIN)` gives each transfer function.

### MNA Stamps

| Component | Equations added |
|-----------|----------------|
| **R** between n1, n2 | KCL n1: `+(V_n1−V_n2)/r1`; KCL n2: `−(V_n1−V_n2)/r1` |
| **C** between n1, n2 | KCL n1: `+s*c1*(V_n1−V_n2)`; KCL n2: `−s*c1*(V_n1−V_n2)` |
| **L** between n1, n2 | KCL n1: `+(V_n1−V_n2)/(s*l1)`; KCL n2: `−(V_n1−V_n2)/(s*l1)` |
| **V** (VIN) at node vn | KCL vn: `+I_VIN`; constraint: `V_vn = VIN` |
| **Q** NPN (B, C, E) | KCL B: `+(V_B−V_E)/Rpi_Q1`<br>KCL C: `+Beta_Q1*(V_B−V_E)/Rpi_Q1`<br>KCL E: `−(1+Beta_Q1)*(V_B−V_E)/Rpi_Q1` |
| **X opamp** (inv=a, noninv=b, out=c) | KCL c: `+(1 + s*Aol_X1/(2*%pi*GBW_X1))*V_c + Aol_X1*(V_a − V_b)` |

### Opamp Stamp Derivation

From `opamp.sub`:
```spice
.subckt opamp 1 2 3   ; 1=inv_in  2=noninv_in  3=out
G1 0 3 2 1 {Aol}      ; VCCS: Aol*(V2-V1) into OUT
R3 3 0 1.             ; 1Ω at output
C3 3 0 {Aol/GBW/2π}  ; pole cap at output
```

R3=1Ω and C3=Aol/(GBW·2π) at the output node, plus the VCCS — no auxiliary variables
needed. Gives: `Vout = Aol*(V+−V−) / (1 + s·Aol/(2π·GBW))`

### BJT Stamp Derivation

Model: IC = Beta · IB (finite beta only; rπ between B and E).

KCL check: contributions at B + C + E sum to zero ✓

---

## `maxima_runner.py`

Generates and runs a Maxima batch script:

```maxima
/* Auto-generated */
ratprint: false$
load("f90")$

/* Declare all symbols */
declare([s, r1, c1, beta_q1, rpi_q1, aol_x1, gbw_x1, VIN], complex)$

/* KCL equations */
eq1: ... = 0$
eq2: ... = 0$

/* Solve */
sol: linsolve([eq1, eq2, ...], [V_N001, V_N002, ..., I_VIN])$

/* Extract transfer functions */
H_Vout: ratsimp(subst(sol, V_Vout) / VIN)$

/* Output with delimiters */
print("===Vout===")$
fortran(H_Vout)$
```

Run as: `maxima --very-quiet --batch=circuit.mac`

Parse stdout: split on `===NodeName===` delimiters to get one Fortran expression per output node.

---

## `fortran_to_python.py`

Translates Maxima's Fortran 77 output to a Python/NumPy expression string:

1. Join continuation lines: strip `     &` prefix from continuation lines and concatenate.
2. The resulting string is already valid Python (`**`, `*`, `/`, `+`, `-` are identical).
3. Safety pass: prefix any math functions (`sqrt` → `np.sqrt`, etc.).

Symbol names (`r1`, `c1`, `s`, `beta_q1`, etc.) become Python variable references as-is.

---

## `codegen.py`

Writes `<name>_analysis.py` containing:

### Default values

```python
r1 = 10e3        # R1 = 10k
c1 = 100e-9      # C1 = 100n
aol_x1 = 1e5     # X1 Aol=100K
gbw_x1 = 10e6    # X1 GBW=10Meg
```

For BJTs, rπ is derived from an assumed 1 mA collector current:

```python
beta_q1 = 100          # from model
ic_q1   = 1e-3         # assumed IC — adjust to match operating point
vt      = 26e-3        # thermal voltage at 300K
rpi_q1  = beta_q1 * vt / ic_q1
```

### Transfer function functions

One per output node:

```python
def tf_vout(freq):
    s = 2j * np.pi * freq
    return <translated expression>
```

### PySide6 UI

- **Left panel**: `QScrollArea` containing one `QCheckBox` per output node + a "Phase"
  `QCheckBox` at the bottom, in a `QVBoxLayout`.
- **Top bar**: "Start Hz" and "Stop Hz" `QDoubleSpinBox` (defaults: 20, 20000) + "Plot" button.
- **Centre**: `FigureCanvasQTAgg`. Primary y-axis: magnitude in dB (`20·log10|H|`).
  If phase checked: twin y-axis with phase in degrees (`np.angle(H, deg=True)`).
- **Frequency sweep**: `np.geomspace(f_start, f_stop, 500)` points.
- Each checked node gets a labelled line; unchecked nodes are hidden.

---

## `ltspice_symbolic.py` (entry point)

```
usage: ltspice_symbolic.py circuit.asc
```

1. Try PyLTSpice to produce `circuit.net`; on failure print fallback instructions and exit.
2. Parse netlist.
3. Build MNA.
4. Run Maxima (error if not on PATH).
5. Translate expressions.
6. Write `circuit_analysis.py`.
7. Print: *"Done. Run: python circuit_analysis.py"*

---

## Deferred (future work)

- PNP BJT (sign-reversed stamps)
- BJT with `ro` (Early effect)
- Operating-point solver (compute rπ from circuit DC solution)
- Editable component value fields in the UI
- Multiple BJT models from `.lib`
