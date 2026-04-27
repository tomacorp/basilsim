# ltspice_symbolic

Symbolic AC analysis of LTspice circuits. Takes an LTspice schematic (`.asc`)
and produces a standalone Python application that plots the frequency response
of every labelled output node, plays audio through the circuit model in
real time, and lets you tune component values interactively with sliders.

## How it works

```
circuit.asc
    │
    ▼  PyLTSpice  (or manual export from LTspice)
circuit.net   ← SPICE netlist
    │
    ▼  netlist.py     — parse components, nodes, .param values, .step sliders
    ▼  simplify.py    — combine series/parallel R/C/L to shrink the system
    ▼  mna.py         — build MNA equation system
    ▼  Maxima or SymPy  — solve symbolically for each transfer function
    ▼  fortran_to_python.py  — translate Maxima Fortran output → NumPy expr
    ▼  codegen.py     — emit circuit_analysis.py
    │
    ▼
circuit_analysis.py   ← run this to see the plots and hear the circuit
```

## Requirements

```bash
pip install sympy PySide6 matplotlib        # always required
brew install maxima                          # for --solver maxima (default)

# Optional — enables audio playback and WAV-file processing
pip install sounddevice scipy

# Optional — accelerates tone synthesis on Apple Silicon / CUDA GPUs
pip install torch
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

# SymPy solver (no Maxima required, slower on large circuits)
python ltspice_symbolic.py  circuit.asc --solver sympy

# Run the generated viewer
python circuit_analysis.py

# Adjust Y-axis range (dB)
python circuit_analysis.py --ymin -40 --ymax 20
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

Commented-out `.step param` lines in the netlist define interactive sliders
in the generated viewer.

## Generated viewer

The viewer is a PySide6 application with two view modes selectable from the
left panel.

### Frequency-domain mode

- **Output nodes** — one checkbox per labelled output node; uncheck to hide
  a trace. Magnitude is plotted in dB on a log frequency axis.
- **Input impedances** — if the solver produced impedance transfer functions
  (keys starting with `Z_`), they appear in a separate subplot below the
  voltage plot, in Ω on a log scale.
- **Phase** checkbox — overlays phase in degrees on a right-hand axis.
- **Start / Stop Hz** — frequency sweep range (default 20 Hz – 20 kHz).
- **Plot** button — recomputes and redraws.
- **Snapshot** button — freezes the current trace as a dashed red reference
  overlay so you can compare before/after a slider move. Also writes the
  current slider values to `latest_values.yaml`.

### Time-domain mode

Plots a band-limited square-wave input alongside the circuit's response for
each selected output node. The x-axis is in milliseconds; the number of
harmonics is automatically limited to 20 kHz.

### Parameter sliders

Any `.step param` line in the netlist appears as a horizontal slider below
the plot. Moving a slider updates the component values, redraws the plot, and
immediately changes the audio output — no restart needed.

### Audio

The viewer can drive audio output in three modes (requires `sounddevice`):

| Mode | Description |
|---|---|
| **Tone** | Synthesises a band-limited square wave at a selectable fundamental frequency (f₀), runs each harmonic through the circuit's transfer function, and plays the result in real time. Arrow keys on the f₀ spinbox step by MIDI semitone. |
| **WAV file** | Loads a WAV file (any sample rate, mono or stereo), resamples to 48 kHz, and streams it through a FIR filter designed from the circuit's frequency response via overlap-add convolution. |
| **Live input** | Routes the selected microphone or line input through the same FIR filter in real-time. |

Filter changes from slider adjustments are applied with per-block IIR
spectral smoothing so there are no clicks or dropouts during tuning.
A **CLIP** indicator lights red when the output exceeds 0 dBFS.

PyTorch (MPS on Apple Silicon, CUDA on Nvidia) is used automatically to
accelerate tone synthesis when many harmonics are needed (low f₀ values).
The fallback is NumPy.

## Debugging Maxima

When using the Maxima solver, the generated batch script is saved as
`ltmax_input.mac` in the same directory as the `.asc` file. Inspect it to
verify the MNA equations and `linsolve` call that were sent to Maxima.

## File layout

```
ltspice_symbolic.py         entry point
src/
  value_parser.py           SPICE suffix notation → float  ("10k" → 10000)
  netlist.py                .net parser, UTF-16 LE support, .param / .step resolution
  simplify.py               series/parallel R/C/L combination before solving
  mna.py                    MNA stamp builder
  maxima_runner.py          Maxima script generation, subprocess, output parsing
  fortran_to_python.py      Maxima Fortran output → Python/NumPy expression
  sympy_solver.py           SymPy alternative solver
  codegen.py                PySide6/matplotlib application generator
PLAN_ltmax.md               Design plan and MNA stamp derivations
```

## Limitations / future work

- PNP BJT not yet supported.
- BJT rπ is estimated from an assumed 1 mA collector current; no DC
  operating-point solver yet.
- Finite-gain / finite-bandwidth opamp model not yet implemented.
- Component value editing via text fields in the UI is not yet implemented.
