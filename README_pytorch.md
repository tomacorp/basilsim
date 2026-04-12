# ltspice_pytorch_symbolic

Symbolic AC analysis of LTspice circuits, with PyTorch-accelerated generated
programs.  Takes an LTspice schematic (`.asc`) and produces a standalone Python
application that plots the frequency response of every labelled output node and
plays filtered audio in real time.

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
circuit_analysis.py   ← run this to see the plots and hear filtered audio
```

The key difference from the plain version is in `codegen.py`.  When emitting
transfer-function code, it uses SymPy to rewrite the symbolic result from
the solver as a polynomial in s with grouped scalar coefficients, and it adds
PyTorch detection code to the generated program for hardware-accelerated audio
synthesis.

## Requirements

```bash
pip install sympy PySide6 matplotlib         # always required
pip install scipy                            # WAV file support
brew install maxima                          # for --solver maxima (default)
pip install torch                            # optional — enables hardware acceleration
```

PyLTSpice is optional.  If it cannot generate the `.net` file automatically
(common on macOS), export it manually from LTspice:

1. Open the schematic in LTspice.
2. Choose **View → SPICE Netlist**.
3. Save as `circuit.net` alongside `circuit.asc`.

## Usage

```bash
# Default: Maxima solver (handles large circuits)
python ltspice_pytorch_symbolic.py  circuit.asc

# SymPy solver (no Maxima required; slow or unusable for large circuits)
python ltspice_pytorch_symbolic.py  circuit.asc --solver sympy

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
statements.  Expressions such as `.param RMID2 {10.002k-RMID1}` are evaluated
with SPICE suffix notation (`k`, `Meg`, `n`, `u`, etc.).

## Generated viewer

The viewer is a PySide6 application:

- **Left panel** — one checkbox per output node; uncheck to hide a trace.
- **Phase** checkbox — overlays phase in degrees on a right-hand axis.
- **Start / Stop Hz** — frequency sweep range (default 20 Hz – 20 kHz).
- **Plot** button — recomputes and redraws.
- **Time domain** mode — displays the steady-state response to a
  band-limited square wave and plays filtered audio.
- **Sliders** — one per `.slider` directive in the schematic; drag to hear
  and see the effect of changing a component value in real time.

Magnitude is plotted in dB on a logarithmic frequency axis.

## Acceleration

### PyTorch device detection

At startup the generated program tries to import PyTorch and selects the
best available compute device:

| Device | Trigger |
|---|---|
| MPS (Apple Metal) | macOS with Apple Silicon or AMD GPU |
| CUDA | NVIDIA GPU |
| CPU | torch installed but no hardware accelerator |
| (disabled) | torch not installed — all numpy |

The device is used only where the computation is large enough to justify the
transfer overhead.  Small arrays always use numpy.

### Transfer function evaluation — polynomial coefficient grouping

The symbolic solver (Maxima or SymPy) returns a transfer function as a
fully-expanded rational polynomial in `s`, one term per product of component
values.  A typical 5th-order EQ circuit yields hundreds of terms, all sharing
the same small set of powers `s¹` through `s⁵`.

`codegen.py` uses SymPy at code-generation time to group these terms by their
power of `s`, producing one scalar expression per polynomial degree.  The
generated transfer-function code has the form:

```python
def tf_vbl(freq):
    # Scalar coefficient sums — cheap Python arithmetic, not numpy
    _n = [c1*c2*r3 + c1*c4*r5 + ...,   # all s⁵ numerator terms summed
          c3*r4 + c5*r6 + ...,           # all s⁴ numerator terms summed
          ...]                           # … down to s⁰
    _d = [...]                           # denominator likewise
    s = 2j * np.pi * freq
    return np.polyval(_n, s) / np.polyval(_d, s)
```

At call time, each entry in `_n` and `_d` is a Python scalar expression
evaluated from the current global variable values — slider changes are picked
up automatically.  The numpy evaluation then performs only
`2 × (N_degree + 1)` array operations regardless of how many terms the
original expanded polynomial contained.

| Circuit | Flat terms | Degrees | Array ops before | Array ops after |
|---|---|---|---|---|
| Simple RC | 1–2 | 1 | 2 | 4 |
| Gyrator EQ (5th order) | ~200/power | 5 | ~200 × 5 | 12 |

Measured on 1 025-point frequency grids (the FIR design grid):

| | Per-node eval | `_design_fir` (3 nodes) |
|---|---|---|
| Flat expression (old) | ~3–4 ms | ~11 ms |
| Grouped polynomial (new) | 0.09 ms | 0.28 ms |

This speedup directly reduces the lag between moving a slider and the audio
filter updating.

### Tone synthesis — torch sin/cos on MPS

The real-time tone player synthesises a band-limited square wave as a sum of
K odd harmonics.  Each audio callback must compute a `(512, K)` array of
sinusoidal outputs — one row per sample, one column per harmonic.

The imaginary-part form used for synthesis decomposes naturally into real
arithmetic:

```
Im[ ch[k] · exp(j·φ) ]  =  Re(ch[k])·sin(φ)  +  Im(ch[k])·cos(φ)
```

Both `sin` and `cos` are pure real operations.  When `harm_phi.size ≥ 16 384`
(approximately K ≥ 32 harmonics, i.e. f₀ ≲ 300 Hz), the generated code uses
`torch.sin` / `torch.cos` on the selected device:

```python
if _torch is not None and harm_phi.size >= _TORCH_HARM_THRESH:
    _ht  = _torch.as_tensor(harm_phi.astype(np.float32), device=_TORCH_DEVICE)
    _chr = _torch.as_tensor(ch.real.astype(np.float32),  device=_TORCH_DEVICE)
    _chi = _torch.as_tensor(ch.imag.astype(np.float32),  device=_TORCH_DEVICE)
    y = (_chr * _torch.sin(_ht) + _chi * _torch.cos(_ht)).sum(dim=1).numpy(force=True)
```

This is MPS-compatible because it uses only float32 real tensors.

| f₀ | K | harm_phi size | numpy time | MPS time |
|---|---|---|---|---|
| 440 Hz | 22 | 11 264 | 0.10 ms | (numpy used) |
| 100 Hz | 100 | 51 200 | 0.70 ms | 0.61 ms |
| 40 Hz | 250 | 128 000 | 1.59 ms | 0.68 ms |

Audio callback budget: 10.7 ms (512 samples at 48 kHz).

## Debugging Maxima

When using the Maxima solver, the generated batch script is saved as
`ltmax_input.mac` in the same directory as the `.asc` file.  Inspect it to
verify the MNA equations and `linsolve` call that were sent to Maxima.

## File layout

```
ltspice_pytorch_symbolic.py   entry point
src/
  value_parser.py             SPICE suffix notation → float  ("10k" → 10000)
  netlist.py                  .net parser, UTF-16 LE support, .param resolution
  mna.py                      MNA stamp builder
  maxima_runner.py            Maxima script generation, subprocess, output parsing
  fortran_to_python.py        Maxima Fortran output → Python/NumPy expression
  sympy_solver.py             SymPy alternative solver
  codegen.py                  PySide6/matplotlib application generator
                              — polynomial coefficient extraction
                              — torch device setup template
                              — torch harmonic synthesis template
PLAN_ltmax.md                 Design plan and MNA stamp derivations
README_pytorch.md             This file
TIME_DOMAIN_pytorch.md        Audio pipeline design and implementation
SQUAREWAVE_THEORY_pytorch.md  Band-limited square wave algorithm and torch path
SLIDER_DYNAMICS.md            IIR spectrum smoothing for click-free parameter changes
```

## Limitations / future work

- PNP BJT not yet supported.
- BJT rπ is estimated from an assumed 1 mA collector current; no DC
  operating-point solver yet.
- Finite-gain / finite-bandwidth opamp model not yet implemented.
- Component value editing in the UI is not yet implemented.
- SymPy solver cannot handle large circuits (many nodes); use Maxima for those.
- MPS does not support float64; the torch harmonic synthesis uses float32
  (sufficient for audio, but note the ~10⁻⁷ precision difference vs numpy).
