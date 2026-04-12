"""
codegen.py  –  Generate the <name>_analysis.py PySide6 application.

Takes the transfer function expressions and component default values from
the netlist and writes a self-contained Python program.
"""

from __future__ import annotations

import re
from pathlib import Path

from src.netlist import Netlist, Component, raw_to_py_expr
from src.value_parser import parse_value

# Regex to detect parameterised raw_value strings like '{RBASS1}=9000'
_PARAM_EXPR_RE = re.compile(r'^\{(.*)\}=')


def _is_plain_number(s: str) -> bool:
    try:
        float(s)
        return True
    except (ValueError, TypeError):
        return False


def _component_py_expr(comp: Component, param_names: set[str]) -> str:
    """
    Return the Python expression for a component's value.

    If the component's value came from a .param expression the expression is
    returned in terms of parameter variable names (e.g. 'rbass1').
    Otherwise the numeric float repr is returned.
    """
    m = _PARAM_EXPR_RE.match(comp.raw_value)
    if m:
        return raw_to_py_expr('{' + m.group(1) + '}', param_names)
    return repr(comp.value) if comp.value is not None else '0'


# ── default-value block ───────────────────────────────────────────────────────

def _component_defaults(
    netlist: Netlist,
    simplified_netlist: Netlist | None = None,
) -> list[str]:
    """
    Return Python assignment lines for all component default values.

    Emission order ensures variables are defined before they are used:
      1. Fixed R/C/L values (plain numeric literals)
      2. Leaf .param values (plain numeric, including slider defaults)
      3. Derived .param expressions (reference other params)
      4. Parameterised R/C/L values (reference param variables)
      5. Q and X (opamp) comments
      6. Combined component expressions (reference component variables)
    """
    param_names = set(netlist.params.keys())
    slider_params = {s.param.upper() for s in netlist.sliders}

    # Split R/C/L components into fixed (plain numeric) and parameterised
    fixed_comps:  list[tuple[Component, str]] = []
    param_comps:  list[tuple[Component, str]] = []
    for comp in netlist.components:
        if comp.type not in ('R', 'C', 'L'):
            continue
        py_expr = _component_py_expr(comp, param_names)
        if _is_plain_number(py_expr):
            fixed_comps.append((comp, py_expr))
        else:
            param_comps.append((comp, py_expr))

    lines: list[str] = []
    lines.append('# ── Component values ──────────────────────────────────────────────────')

    # 1. Fixed component values
    for comp, py_expr in fixed_comps:
        lines.append(f'{comp.name.lower()} = {py_expr}  # {comp.name} = {comp.raw_value}')

    # 2 & 3. .param values in resolution order (leaf first, then derived)
    if netlist.param_order:
        lines.append('')
        lines.append('# ── Parameters ────────────────────────────────────────────────────────')
        # Leaf params (plain numeric) — sliders show a comment
        for name in netlist.param_order:
            expr = netlist.param_exprs.get(name, repr(netlist.params[name]))
            if not _is_plain_number(expr):
                continue
            tag = '  # slider' if name.upper() in slider_params else ''
            lines.append(f'{name.lower()} = {expr}{tag}')
        # Derived params (expressions)
        for name in netlist.param_order:
            expr = netlist.param_exprs.get(name, repr(netlist.params[name]))
            if _is_plain_number(expr):
                continue
            lines.append(f'{name.lower()} = {expr}  # .param {name}')

    # 4. Parameterised component values
    if param_comps:
        lines.append('')
        lines.append('# ── Parameterised component values ────────────────────────────────────')
        for comp, py_expr in param_comps:
            lines.append(f'{comp.name.lower()} = {py_expr}  # {comp.name} = {comp.raw_value}')

    # 5. Q and X (opamp) — comments only
    for comp in netlist.components:
        name = comp.name.lower()
        if comp.type == 'X':
            subckt = comp.params.get('subckt', '').lower()
            if subckt == 'opamp':
                lines.append(f'# {comp.name}: ideal opamp (infinite gain, no rolloff)')
        elif comp.type == 'Q':
            model = comp.params.get('model', '')
            lines.append(f'# BJT {comp.name}  model={model}')
            lines.append(f'beta_{name} = 100  # adjust to actual beta')
            lines.append(f'ic_{name}   = 1e-3  # assumed IC (A) — set per operating point')
            lines.append(f'vt_{name}   = 26e-3  # thermal voltage at 300 K')
            lines.append(f'rpi_{name}  = beta_{name} * vt_{name} / ic_{name}')

    # 6. Combined component expressions
    if simplified_netlist is not None:
        combined = [
            c for c in simplified_netlist.components
            if '_combination_expr' in c.params
        ]
        if combined:
            lines.append('')
            lines.append('# ── Series/parallel combinations ──────────────────────────────────────')
            for comp in combined:
                var  = comp.name.lower()
                expr = comp.params['_combination_expr']
                kind = comp.params['_combination_kind']
                orig = (
                    ' + '.join(comp.params['_components'])
                    if kind == 'series'
                    else ' || '.join(comp.params['_components'])
                )
                lines.append(f'{var} = {expr}  # {kind}: {orig}')

    return lines


# ── slider / recompute block ──────────────────────────────────────────────────

def _sliders_and_recompute(
    netlist: Netlist,
    simplified_netlist: Netlist | None = None,
) -> str:
    """
    Generate the _SLIDERS dict, _fmt_spice helper, and _recompute_derived()
    function for the analysis script.
    """
    param_names = set(netlist.params.keys())

    # ── _SLIDERS dict ─────────────────────────────────────────────────────
    # Build a map from upper-case component name → value for the fallback below
    _comp_values = {c.name.upper(): c.value for c in netlist.components
                    if c.value is not None}

    slider_lines = ['_SLIDERS = {']
    for s in netlist.sliders:
        var = s.param.lower()
        # 1. .param resolved value (covers RBASS1, RMID1, …)
        default = netlist.params.get(s.param) \
               or netlist.params.get(s.param.upper())
        # 2. Component value on the schematic (covers C4, C5, C2, …)
        if default is None:
            default = _comp_values.get(s.param.upper())
        # 3. Fallback to range minimum
        if default is None:
            default = s.min_val
        slider_lines.append(
            f"    {var!r}: {{'label': {s.param!r}, "
            f"'min': {s.min_val!r}, 'max': {s.max_val!r}, "
            f"'default': {default!r}}},"
        )
    slider_lines.append('}')

    # ── _fmt_spice ────────────────────────────────────────────────────────
    fmt_fn = '''\
def _fmt_spice(val: float) -> str:
    """Format a float as a SPICE-style string (e.g. 9000.0 → '9k')."""
    if val == 0.0:
        return '0'
    abs_val = abs(val)
    for sfx, scale in [('G', 1e9), ('Meg', 1e6), ('k', 1e3), ('', 1.0),
                        ('m', 1e-3), ('u', 1e-6), ('n', 1e-9), ('p', 1e-12)]:
        if abs_val >= scale:
            return f'{val / scale:.4g}{sfx}'
    return f'{val:.4g}'\
'''

    # ── _recompute_derived body ───────────────────────────────────────────
    recompute_stmts: list[str] = []

    # Derived .param expressions (in resolution order)
    for name in netlist.param_order:
        expr = netlist.param_exprs.get(name, '')
        if not _is_plain_number(expr):
            recompute_stmts.append(f'{name.lower()} = {expr}')

    # Parameterised component values
    for comp in netlist.components:
        if comp.type not in ('R', 'C', 'L'):
            continue
        py_expr = _component_py_expr(comp, param_names)
        if not _is_plain_number(py_expr):
            recompute_stmts.append(f'{comp.name.lower()} = {py_expr}')

    # Combined component expressions
    if simplified_netlist is not None:
        for comp in simplified_netlist.components:
            if '_combination_expr' in comp.params:
                recompute_stmts.append(
                    f"{comp.name.lower()} = {comp.params['_combination_expr']}"
                )

    if recompute_stmts:
        body_lines = ["    _code = ("]
        for stmt in recompute_stmts:
            body_lines.append(f"        {(stmt + chr(10))!r}")
        body_lines.append("    )")
        body_lines.append("    exec(_code, globals())  # noqa: S102")
    else:
        body_lines = ["    pass"]

    recompute_fn = 'def _recompute_derived():\n' + '\n'.join(body_lines)

    return '\n'.join(slider_lines) + '\n\n' + fmt_fn + '\n\n' + recompute_fn


# ── transfer-function functions ───────────────────────────────────────────────

def _try_extract_poly_coeffs(
    python_expr: str,
) -> tuple[list[str], list[str]] | None:
    """
    Parse a rational-polynomial-in-s expression and return coefficient lists.

    Both the numerator and denominator are treated as polynomials in 's' whose
    coefficients are expressions in circuit component variables (c1, r3, …).

    Returns (num_coeffs, den_coeffs) — lists of Python expression strings,
    highest power of s first — or None if extraction fails for any reason.

    The returned strings are valid Python that can be embedded directly into a
    list literal; at runtime they are evaluated using the global component
    variable namespace so they pick up current slider values automatically.
    """
    try:
        import sympy as sp

        s_sym = sp.Symbol('s')

        # Discover all lowercase identifiers used as circuit variables.
        idents = set(re.findall(r'\b([a-z][a-z0-9_]*)\b', python_expr))
        excluded = {
            's', 'np', 'pi', 'j', 'abs', 'exp', 'log', 'sqrt',
            'sin', 'cos', 'real', 'imag', 'conj', 'inf', 'nan',
        }
        syms: dict = {name: sp.Symbol(name) for name in idents - excluded}
        syms['s'] = s_sym

        # Build the SymPy expression from the Python expression string.
        expr = eval(python_expr, {'__builtins__': {}}, syms)  # noqa: S307

        # Split into numerator and denominator polynomials.
        num, den = sp.fraction(expr)

        # Collect coefficients grouped by power of s.
        num_poly = sp.Poly(num, s_sym, domain='EX')
        den_poly = sp.Poly(den, s_sym, domain='EX')

        num_strs = [str(c) for c in num_poly.all_coeffs()]
        den_strs = [str(c) for c in den_poly.all_coeffs()]

        # Sanity: no coefficient should still contain 's' (non-polynomial).
        if any('s' in cs for cs in num_strs + den_strs):
            return None

        return num_strs, den_strs

    except Exception:  # noqa: BLE001
        return None


def _tf_function(node: str, python_expr: str, netlist: Netlist) -> list[str]:
    """Return lines for one transfer-function function.

    When SymPy can parse the expression, the function pre-groups all terms by
    their power of s into scalar coefficient sums computed at call time.  This
    reduces evaluation from O(N_terms × N_freq) to O(N_degree × N_freq) array
    operations — a ~40× speedup for high-order circuits with many expanded
    terms.  Falls back to the flat expanded expression if parsing fails.
    """
    func_name = f'tf_{node.lower()}'
    lines: list[str] = []
    lines.append(f'def {func_name}(freq):')

    poly = _try_extract_poly_coeffs(python_expr)
    if poly is not None:
        num_strs, den_strs = poly
        lines.append(f'    # Scalar coefficient sums per power of s (high → low).')
        lines.append(f'    # Each entry is a Python expression evaluated from globals,')
        lines.append(f'    # so slider changes are picked up automatically.')
        lines.append(f'    _n = [{", ".join(num_strs)}]')
        lines.append(f'    _d = [{", ".join(den_strs)}]')
        lines.append(f'    s = 2j * np.pi * freq')
        lines.append(f'    return np.polyval(_n, s) / np.polyval(_d, s)')
    else:
        lines.append(f'    s = 2j * np.pi * freq')
        lines.append(f'    return {python_expr}')

    return lines


# ── UI template ───────────────────────────────────────────────────────────────

_UI_TEMPLATE = '''\
"""
{title} — frequency-response analyser
Generated by ltspice_symbolic.py
"""

import argparse
import math
import os
import threading
import sys
import numpy as np
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget,
    QVBoxLayout, QHBoxLayout, QCheckBox,
    QLabel, QDoubleSpinBox, QPushButton,
    QScrollArea, QFrame, QSlider, QGridLayout,
    QRadioButton, QButtonGroup, QStackedWidget,
    QFileDialog,
)
from PySide6.QtCore import Qt, QTimer
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure
try:
    import scipy.io.wavfile as _wavfile
    import scipy.signal as _ss
    _SCIPY_OK = True
except ImportError:
    _SCIPY_OK = False

try:
    import torch as _torch
    if _torch.backends.mps.is_available():
        _TORCH_DEVICE = _torch.device('mps')
    elif _torch.cuda.is_available():
        _TORCH_DEVICE = _torch.device('cuda')
    else:
        _TORCH_DEVICE = _torch.device('cpu')
    _torch.zeros(1, device=_TORCH_DEVICE)   # warm up
except (ImportError, Exception):
    _torch = None
    _TORCH_DEVICE = None

# ══════════════════════════════════════════════════════════════════════════════
{defaults}

# ══════════════════════════════════════════════════════════════════════════════
{sliders_block}

# ══════════════════════════════════════════════════════════════════════════════
{tf_functions}

# Map node name → transfer-function callable
OUTPUT_NODES = {{
{node_map}}}

# ══════════════════════════════════════════════════════════════════════════════

class _MidiSpinBox(QDoubleSpinBox):
    """QDoubleSpinBox whose up/down arrows step to adjacent MIDI note frequencies.

    Up by 1 → lowest note whose frequency is strictly above the current value.
    Down by 1 → highest note whose frequency is strictly below the current value.
    Page-up/down (steps > 1) jumps that many semitones.
    """

    def stepBy(self, steps: int) -> None:
        f = self.value()
        n = 69.0 + 12.0 * math.log2(max(f, 1.0) / 440.0)
        # round() rather than floor/ceil: the stored value may be slightly
        # below the true MIDI frequency due to decimal rounding in the spinbox,
        # which would make floor give the wrong (current) note instead of advancing.
        n_target = round(n) + steps
        f_target = 440.0 * (2.0 ** ((n_target - 69.0) / 12.0))
        self.setValue(max(self.minimum(), min(self.maximum(), f_target)))


class _AudioPlayer:
    """Continuous real-time audio via a sounddevice output stream.

    Parameters are updated atomically from the GUI thread using a lock.
    The audio callback reads the latest values each block so that f0 and
    circuit-response changes are heard immediately with no gap or restart.

    Phase is tracked as a scalar fundamental accumulator phi (radians).
    Every harmonic n has phase n*phi, so a change in f0 is glitch-free:
    the harmonics continue from wherever phi currently is.

    Audio bandwidth is capped at 20 kHz (human hearing limit), which also
    keeps the callback fast enough at low f0 values.
    """

    SAMPLE_RATE = 48_000
    BLOCK_SIZE  = 512        # ~10.7 ms per callback
    AUDIO_BW    = 20_000.0  # Hz — cap harmonics at hearing limit

    def __init__(self):
        self._lock      = threading.Lock()
        # Parameters written by GUI thread, read by callback
        self._f0        = 440.0
        self._ns        = np.array([1.0])
        self._ch        = np.array([4.0 / np.pi + 0j])  # target coeffs * H_n, shape (K,)
        # Smoothed coefficients — written and read only by the callback thread
        self._ch_smooth = None
        # Phase accumulator — written and read only by the callback thread
        self._phi       = 0.0
        self._stream    = None
        self.clip_flag  = False   # set True by callback; read+cleared by GUI timer

    # Input square wave is placed at this level (dB below full scale).
    # Output amplitude is relative to this: a flat-response circuit plays
    # at exactly INPUT_DBFS; gain/cut in the circuit raises/lowers the level.
    INPUT_DBFS = -15.0

    def set_params(self, f0: float, ns: np.ndarray,
                   coeffs: np.ndarray, H_n: np.ndarray) -> None:
        """Update synthesis parameters from the GUI thread (thread-safe).

        Scale is fixed: the input band-limited square wave plays at INPUT_DBFS.
        The scale is computed once here (not per-block) and absorbed into _ch.
        """
        # Measure the actual peak of the input square wave over one period
        SR    = self.SAMPLE_RATE
        n_ref = max(512, round(SR / float(f0)))
        t_ref = np.arange(n_ref) / SR
        phi_r = 2.0 * np.pi * float(f0) * t_ref          # fundamental phase
        x_ref = (coeffs * np.sin(ns[np.newaxis, :] * phi_r[:, np.newaxis])).sum(axis=1)
        ref_peak = float(np.max(np.abs(x_ref)))

        target = 10.0 ** (self.INPUT_DBFS / 20.0)        # ≈ 0.178 for -15 dBFS
        scale  = target / ref_peak if ref_peak > 1e-12 else target

        ch = (coeffs * H_n * scale).astype(complex)
        with self._lock:
            if len(ns) != len(self._ns):
                # Harmonic count changed (f0 change): reset smooth state
                self._ch_smooth = None
            self._f0 = float(f0)
            self._ns = ns
            self._ch = ch

    def start(self) -> bool:
        """Open and start the output stream. Returns False if sounddevice unavailable."""
        if self._stream is not None:
            return True
        try:
            import sounddevice as sd
        except ImportError:
            return False
        self._phi = 0.0
        self._stream = sd.OutputStream(
            samplerate = self.SAMPLE_RATE,
            blocksize  = self.BLOCK_SIZE,
            channels   = 1,
            dtype      = 'float32',
            callback   = self._callback,
        )
        self._stream.start()
        return True

    def stop(self) -> None:
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None

    def is_active(self) -> bool:
        return self._stream is not None and self._stream.active

    def _callback(self, outdata: np.ndarray, frames: int, time_info, status) -> None:
        with self._lock:
            f0          = self._f0
            ns          = self._ns
            ch_target   = self._ch
            reset_smooth = self._ch_smooth is None or len(self._ch_smooth) != len(ch_target)

        SR   = self.SAMPLE_RATE
        dphi = 2.0 * np.pi * f0 / SR        # fundamental phase advance per sample

        # Phase of the fundamental at each sample in this block
        phi_s = self._phi + dphi * np.arange(frames)   # shape (frames,)
        self._phi = (self._phi + dphi * frames) % (2.0 * np.pi)

        # Smooth coefficients toward target (callback thread only)
        if reset_smooth:
            self._ch_smooth = ch_target.copy()
        else:
            self._ch_smooth += _SMOOTH_ALPHA * (ch_target - self._ch_smooth)
        ch = self._ch_smooth

        # Harmonic phases: shape (frames, K)
        harm_phi = ns[np.newaxis, :] * phi_s[:, np.newaxis]

        # y = Im[ sum_k ch[k] * exp(j*harm_phi[:,k]) ]
        #   = sum_k [ Re(ch[k])*sin(harm_phi[:,k]) + Im(ch[k])*cos(harm_phi[:,k]) ]
        # The sin/cos decomposition is pure real arithmetic — MPS-compatible.
        if _torch is not None and harm_phi.size >= _TORCH_HARM_THRESH:
            _ht  = _torch.as_tensor(harm_phi.astype(np.float32), device=_TORCH_DEVICE)
            _chr = _torch.as_tensor(ch.real.astype(np.float32),  device=_TORCH_DEVICE)
            _chi = _torch.as_tensor(ch.imag.astype(np.float32),  device=_TORCH_DEVICE)
            y = (_chr * _torch.sin(_ht) + _chi * _torch.cos(_ht)) \
                    .sum(dim=1).numpy(force=True)
        else:
            y = (ch[np.newaxis, :] * np.exp(1j * harm_phi)).sum(axis=1).imag

        # Detect and flag clipping before hard-clamping
        if np.any(np.abs(y) > 1.0):
            self.clip_flag = True
        outdata[:, 0] = np.clip(y, -1.0, 1.0).astype(np.float32)


# ── WAV-file-through-filter support ──────────────────────────────────────────

_FIR_L            = 2048   # FIR filter length in samples (~42.7 ms at 48 kHz)
_OLA_M            = 4096   # overlap-add FFT size (must be >= _FIR_L + BLOCK_SIZE - 1)
_SMOOTH_ALPHA     = 0.25   # per-block IIR smoothing coefficient (τ ≈ 37 ms at 48 kHz/512)
# Minimum harm_phi array size (frames × K) to prefer torch over numpy for tone synthesis.
# At 512 samples/block: threshold ≈ K ≥ 32 harmonics, i.e. f0 ≲ 300 Hz.
_TORCH_HARM_THRESH = 16384


def _design_fir(H_avg_func, L: int, SR: int) -> np.ndarray:
    """Design an FIR filter matching H_avg_func via frequency sampling + Hann window."""
    freqs  = np.arange(L // 2 + 1, dtype=float) * SR / L
    H      = np.broadcast_to(np.asarray(H_avg_func(freqs), dtype=complex),
                              freqs.shape).copy()
    H_full = np.concatenate([H, np.conj(H[-2:0:-1])])
    h      = np.real(np.fft.ifft(H_full))
    h      = np.roll(h, L // 2)
    h     *= np.hanning(L)
    return h.astype(np.float64)


def _load_wav_file(path: str) -> np.ndarray:
    """Load a WAV, convert to mono float32, resample to 48 kHz, normalise to INPUT_DBFS."""
    import math as _math
    if not _SCIPY_OK:
        raise RuntimeError("scipy is not installed — pip install scipy")
    SR_out = 48_000
    SR_wav, data = _wavfile.read(path)
    if data.dtype == np.int16:
        data = data.astype(np.float32) / 32768.0
    elif data.dtype == np.int32:
        data = data.astype(np.float32) / 2.0 ** 31
    elif data.dtype == np.uint8:
        data = (data.astype(np.float32) - 128.0) / 128.0
    else:
        data = data.astype(np.float32)
    if data.ndim > 1:
        data = data.mean(axis=1).astype(np.float32)
    if SR_wav != SR_out:
        g    = _math.gcd(SR_wav, SR_out)
        data = _ss.resample_poly(data, SR_out // g, SR_wav // g).astype(np.float32)
    peak = float(np.max(np.abs(data)))
    if peak > 1e-12:
        target = 10.0 ** (_AudioPlayer.INPUT_DBFS / 20.0)
        data   = (data * (target / peak)).astype(np.float32)
    return data


class _WavPlayer:
    """Stream a WAV file through a FIR circuit filter via overlap-add convolution.

    The FIR coefficients are crossfaded on parameter changes so that filter
    updates are heard without clicks or gaps.
    """

    SAMPLE_RATE = 48_000
    BLOCK_SIZE  = _AudioPlayer.BLOCK_SIZE

    def __init__(self):
        self._lock        = threading.Lock()
        self._wav_data    = None    # np.ndarray float32 or None
        self._wav_pos     = 0
        self._H_FFT       = None    # target filter spectrum, written by GUI thread
        self._H_FFT_smooth = None   # smoothed spectrum, written only by callback thread
        self._overlap     = np.zeros(_FIR_L - 1)
        self._stream      = None
        self.clip_flag    = False

    def has_wav(self) -> bool:
        with self._lock:
            return self._wav_data is not None

    def set_wav_data(self, data: np.ndarray) -> None:
        with self._lock:
            self._wav_data = data
            self._wav_pos  = 0
            self._overlap  = np.zeros(_FIR_L - 1)

    def set_filter_params(self, H_avg_func) -> None:
        h     = _design_fir(H_avg_func, _FIR_L, self.SAMPLE_RATE)
        H_new = np.fft.rfft(h, n=_OLA_M)
        with self._lock:
            self._H_FFT = H_new

    def start(self) -> bool:
        if self._stream is not None:
            return True
        try:
            import sounddevice as sd
        except ImportError:
            return False
        self._stream = sd.OutputStream(
            samplerate=self.SAMPLE_RATE, blocksize=self.BLOCK_SIZE,
            channels=1, dtype='float32', callback=self._callback)
        self._stream.start()
        return True

    def stop(self) -> None:
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None

    def is_active(self) -> bool:
        return self._stream is not None and self._stream.active

    def _callback(self, outdata, frames, time_info, status):
        with self._lock:
            wav      = self._wav_data
            pos      = self._wav_pos
            H_target = self._H_FFT
        if wav is None or H_target is None:
            outdata[:] = 0
            return
        # Read block (looping)
        end = pos + frames
        if end <= len(wav):
            block = wav[pos:end]
        else:
            block = np.concatenate([wav[pos:], wav[:end - len(wav)]])
        with self._lock:
            self._wav_pos = end % len(wav)
        # Smooth filter spectrum toward target (IIR, callback thread only)
        if self._H_FFT_smooth is None:
            self._H_FFT_smooth = H_target.copy()
        else:
            self._H_FFT_smooth += _SMOOTH_ALPHA * (H_target - self._H_FFT_smooth)
        H_use = self._H_FFT_smooth
        # Overlap-add convolution
        X      = np.fft.rfft(block.astype(np.float64), n=_OLA_M)
        y_full = np.fft.irfft(X * H_use, n=_OLA_M)
        with self._lock:
            ov     = self._overlap
            y_out  = y_full[:frames] + ov[:frames]
            new_ov = np.zeros(_FIR_L - 1)
            new_ov[:_FIR_L - 1 - frames] = ov[frames:]        # slide old tail
            new_ov += y_full[frames : frames + _FIR_L - 1]    # add new tail
            self._overlap = new_ov
        y_out = y_out.astype(np.float32)
        if np.any(np.abs(y_out) > 1.0):
            self.clip_flag = True
        outdata[:, 0] = np.clip(y_out, -1.0, 1.0)


class MplCanvas(FigureCanvasQTAgg):
    def __init__(self):
        self.fig = Figure(figsize=(8, 5), tight_layout=True)
        self.ax  = self.fig.add_subplot(111)
        super().__init__(self.fig)


class MainWindow(QMainWindow):
    def __init__(self, ymin: float, ymax: float):
        super().__init__()
        self._ymin = ymin
        self._ymax = ymax
        self.setWindowTitle("{title}")

        # ── central widget ────────────────────────────────────────────────
        central = QWidget()
        self.setCentralWidget(central)
        root = QHBoxLayout(central)

        # ── left panel ────────────────────────────────────────────────────
        left_frame = QFrame()
        left_frame.setFrameShape(QFrame.StyledPanel)
        left_frame.setFixedWidth(180)
        left_layout = QVBoxLayout(left_frame)
        left_layout.setAlignment(Qt.AlignTop)

        left_layout.addWidget(QLabel("<b>View mode</b>"))
        self._mode_group = QButtonGroup(self)
        self._fd_radio = QRadioButton("Frequency response")
        self._td_radio = QRadioButton("Time domain")
        self._fd_radio.setChecked(True)
        self._mode_group.addButton(self._fd_radio)
        self._mode_group.addButton(self._td_radio)
        left_layout.addWidget(self._fd_radio)
        left_layout.addWidget(self._td_radio)
        left_layout.addSpacing(8)

        left_layout.addWidget(QLabel("<b>Output nodes</b>"))

        self.node_checks: dict[str, QCheckBox] = {{}}
        for node in OUTPUT_NODES:
            cb = QCheckBox(node)
            cb.setChecked(node.upper() == 'VOUT')
            self.node_checks[node] = cb
            left_layout.addWidget(cb)

        left_layout.addSpacing(16)
        self.phase_check = QCheckBox("Phase (°)")
        self.phase_check.setChecked(False)
        left_layout.addWidget(self.phase_check)

        scroll = QScrollArea()
        scroll.setWidget(left_frame)
        scroll.setWidgetResizable(True)
        scroll.setFixedWidth(200)
        root.addWidget(scroll)

        # ── right panel ───────────────────────────────────────────────────
        right = QWidget()
        right_layout = QVBoxLayout(right)

        # ── control row (stacked: freq-domain page / time-domain page) ──────
        # Page 0: frequency-domain controls
        fd_ctrl = QWidget()
        fd_layout = QHBoxLayout(fd_ctrl)
        fd_layout.setContentsMargins(0, 0, 0, 0)
        fd_layout.addWidget(QLabel("Start Hz:"))
        self.f_start = QDoubleSpinBox()
        self.f_start.setRange(0.001, 1e9)
        self.f_start.setDecimals(2)
        self.f_start.setValue(20.0)
        fd_layout.addWidget(self.f_start)
        fd_layout.addWidget(QLabel("Stop Hz:"))
        self.f_stop = QDoubleSpinBox()
        self.f_stop.setRange(0.001, 1e9)
        self.f_stop.setDecimals(2)
        self.f_stop.setValue(20000.0)
        fd_layout.addWidget(self.f_stop)
        btn = QPushButton("Plot")
        btn.clicked.connect(self._plot)
        fd_layout.addWidget(btn)
        fd_layout.addStretch()

        # Page 1: time-domain controls
        td_ctrl = QWidget()
        td_layout = QHBoxLayout(td_ctrl)
        td_layout.setContentsMargins(0, 0, 0, 0)

        # Source selection
        self._src_group = QButtonGroup(self)
        self._src_tone = QRadioButton("Tone")
        self._src_wav  = QRadioButton("WAV file")
        self._src_tone.setChecked(True)
        self._src_group.addButton(self._src_tone)
        self._src_group.addButton(self._src_wav)
        td_layout.addWidget(self._src_tone)
        td_layout.addWidget(self._src_wav)
        td_layout.addSpacing(8)

        # Tone source controls
        self._tone_widget = QWidget()
        _tone_hl = QHBoxLayout(self._tone_widget)
        _tone_hl.setContentsMargins(0, 0, 0, 0)
        _tone_hl.addWidget(QLabel("f\u2080 (Hz):"))
        self.f0_spin = _MidiSpinBox()
        self.f0_spin.setRange(40.0, 2000.0)
        self.f0_spin.setDecimals(2)
        self.f0_spin.setAccelerated(True)
        self.f0_spin.setValue(440.0)
        _tone_hl.addWidget(self.f0_spin)
        td_layout.addWidget(self._tone_widget)

        # WAV source controls
        self._wav_widget = QWidget()
        _wav_hl = QHBoxLayout(self._wav_widget)
        _wav_hl.setContentsMargins(0, 0, 0, 0)
        self._load_wav_btn = QPushButton("Load WAV\u2026")
        self._load_wav_btn.setFixedWidth(90)
        self._wav_name_lbl = QLabel("(no file)")
        self._wav_name_lbl.setFixedWidth(160)
        _wav_hl.addWidget(self._load_wav_btn)
        _wav_hl.addWidget(self._wav_name_lbl)
        self._wav_widget.setVisible(False)
        td_layout.addWidget(self._wav_widget)

        td_layout.addSpacing(8)
        self._audio_btn = QPushButton("\u25b6 Play")
        self._audio_btn.setCheckable(True)
        self._audio_btn.setFixedWidth(72)
        td_layout.addWidget(self._audio_btn)
        self._clip_lbl = QLabel("CLIP")
        self._clip_lbl.setFixedWidth(36)
        self._clip_lbl.setAlignment(Qt.AlignCenter)
        self._clip_lbl.setStyleSheet(
            "background:#333; color:#666; border-radius:3px; font-weight:bold;")
        td_layout.addWidget(self._clip_lbl)
        td_layout.addStretch()

        # audio state
        self._audio_player = _AudioPlayer()
        self._wav_player   = _WavPlayer()
        self._clip_hold    = 0   # ticks remaining to display clip light
        self._clip_timer   = QTimer(self)
        self._clip_timer.setInterval(50)   # poll every 50 ms
        self._clip_timer.timeout.connect(self._check_clip)

        self.ctrl_stack = QStackedWidget()
        self.ctrl_stack.addWidget(fd_ctrl)   # index 0
        self.ctrl_stack.addWidget(td_ctrl)   # index 1
        right_layout.addWidget(self.ctrl_stack)

        # canvas
        self.canvas = MplCanvas()
        right_layout.addWidget(self.canvas)

        # ── parameter sliders (below canvas, two columns) ─────────────────
        self._sliders: dict[str, tuple] = {{}}
        if _SLIDERS:
            slider_panel = QWidget()
            grid = QGridLayout(slider_panel)
            grid.setContentsMargins(4, 6, 4, 4)
            grid.setHorizontalSpacing(20)
            grid.setVerticalSpacing(2)
            for idx, (var, spec) in enumerate(_SLIDERS.items()):
                row, col = divmod(idx, 2)
                grp = QWidget()
                hl  = QHBoxLayout(grp)
                hl.setContentsMargins(0, 0, 0, 0)
                lbl = QLabel(spec['label'] + ':')
                lbl.setFixedWidth(70)
                sl = QSlider(Qt.Horizontal)
                sl.setRange(0, 99)
                rng = spec['max'] - spec['min']
                init_pos = round((spec['default'] - spec['min']) / rng * 99) if rng else 0
                sl.setValue(init_pos)
                val_lbl = QLabel(_fmt_spice(spec['default']))
                val_lbl.setFixedWidth(58)
                val_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
                hl.addWidget(lbl)
                hl.addWidget(sl)
                hl.addWidget(val_lbl)
                grid.addWidget(grp, row, col)
                self._sliders[var] = (sl, val_lbl, spec)
                sl.valueChanged.connect(self._on_slider_changed)
            right_layout.addWidget(slider_panel)

        root.addWidget(right)

        # connect signals
        for cb in self.node_checks.values():
            cb.stateChanged.connect(self._update_visibility)
        self.phase_check.stateChanged.connect(self._plot)
        self._fd_radio.toggled.connect(self._on_mode_changed)
        self.f0_spin.valueChanged.connect(self._plot)
        self._audio_btn.toggled.connect(self._toggle_audio)
        self._src_tone.toggled.connect(self._on_source_changed)
        self._load_wav_btn.clicked.connect(self._on_load_wav)

        self._plot()

    def _on_slider_changed(self):
        for var, (sl, val_lbl, spec) in self._sliders.items():
            frac = sl.value() / 99.0
            val  = spec['min'] + frac * (spec['max'] - spec['min'])
            val_lbl.setText(_fmt_spice(val))
            globals()[var] = val
        _recompute_derived()
        self._plot()

    def _on_mode_changed(self):
        is_td = self._td_radio.isChecked()
        self.ctrl_stack.setCurrentIndex(1 if is_td else 0)
        self.phase_check.setEnabled(not is_td)
        if not is_td:
            self._audio_btn.setChecked(False)  # stops audio via _toggle_audio
        self._plot()

    def _plot(self):
        if self._td_radio.isChecked():
            self._plot_time()
        else:
            self._plot_freq()

    def _plot_freq(self):
        # Clear the whole figure so twin axes from previous calls are removed
        self.canvas.fig.clear()
        ax = self.canvas.fig.add_subplot(111)
        self.canvas.ax = ax

        freq = np.geomspace(self.f_start.value(), self.f_stop.value(), 500)
        show_phase = self.phase_check.isChecked()
        ax2 = ax.twinx() if show_phase else None
        if ax2 is not None:
            ax2.set_ylabel("Phase (\u00b0)", color="tab:orange")

        for node, tf_func in OUTPUT_NODES.items():
            if not self.node_checks[node].isChecked():
                continue
            H = np.broadcast_to(np.asarray(tf_func(freq)), freq.shape)
            mag_db = 20 * np.log10(np.abs(H) + 1e-300)
            ax.plot(freq, mag_db, label=node)
            if ax2 is not None:
                phase = np.angle(H, deg=True)
                ax2.plot(freq, phase, linestyle='--', color='tab:orange', alpha=0.6)

        ax.set_xscale("log")
        ax.set_ylim(self._ymin, self._ymax)
        ax.set_xlabel("Frequency (Hz)")
        ax.set_ylabel("Magnitude (dB)")
        ax.set_title("{title}")
        ax.grid(True, which="both", linestyle=":", alpha=0.5)
        if any(cb.isChecked() for cb in self.node_checks.values()):
            ax.legend()
        self.canvas.fig.tight_layout()
        self.canvas.draw()

    def _plot_time(self):
        self.canvas.fig.clear()
        ax = self.canvas.fig.add_subplot(111)
        self.canvas.ax = ax

        f0        = self.f0_spin.value()
        BW        = 20_000.0
        N_PERIODS = 2
        N_POINTS  = 1000

        # Odd harmonics up to bandwidth
        ns     = np.arange(1, int(BW / f0) + 1, 2)           # shape (K,)
        fn     = ns * f0                                        # Hz, shape (K,)
        coeffs = (4.0 / np.pi) / ns                            # shape (K,)

        # Time axis: N_PERIODS full periods, in milliseconds for display
        t      = np.linspace(0.0, N_PERIODS / f0, N_POINTS, endpoint=False)
        t_ms   = t * 1000.0

        # Phase matrix: shape (N_POINTS, K)
        phase  = 2.0 * np.pi * fn[np.newaxis, :] * t[:, np.newaxis]

        # Input band-limited square wave (gray dashed reference)
        x = (coeffs * np.sin(phase)).sum(axis=1)
        ax.plot(t_ms, x, color='0.70', linestyle='--', linewidth=1.0,
                label='Input (sq. wave)')

        # Output for each selected node
        for node, tf_func in OUTPUT_NODES.items():
            if not self.node_checks[node].isChecked():
                continue
            H_n = np.broadcast_to(
                np.asarray(tf_func(fn), dtype=complex), fn.shape
            )
            y = ((coeffs * H_n)[np.newaxis, :] * np.exp(1j * phase)) \
                    .sum(axis=1).imag
            ax.plot(t_ms, y, label=node)

        ax.set_xlabel("Time (ms)")
        ax.set_ylabel("Amplitude")
        ax.set_title(f"{{self.windowTitle()}}  \u2014  time domain  (f\u2080 = {{f0:.1f}} Hz)")
        ax.grid(True, linestyle=':', alpha=0.5)
        if any(cb.isChecked() for cb in self.node_checks.values()):
            ax.legend()
        self.canvas.fig.tight_layout()
        self.canvas.draw()
        self._update_audio_params()

    def _update_visibility(self):
        self._plot()

    # ── audio ─────────────────────────────────────────────────────────────

    def _on_source_changed(self) -> None:
        is_wav = self._src_wav.isChecked()
        self._tone_widget.setVisible(not is_wav)
        self._wav_widget.setVisible(is_wav)
        if self._audio_btn.isChecked():
            self._audio_btn.setChecked(False)   # stop via _toggle_audio

    def _on_load_wav(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Open WAV file", "", "WAV files (*.wav);;All files (*)")
        if not path:
            return
        self._wav_name_lbl.setText("Loading\u2026")
        self._wav_name_lbl.repaint()

        def _worker():
            try:
                data = _load_wav_file(path)
                QTimer.singleShot(0, self, lambda d=data, p=path: self._on_wav_loaded(p, d))
            except Exception as exc:
                QTimer.singleShot(0, self, lambda e=str(exc): self._on_wav_load_error(e))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_wav_loaded(self, path: str, data: np.ndarray) -> None:
        self._wav_player.set_wav_data(data)
        name = os.path.basename(path)
        if len(name) > 22:
            name = name[:19] + '\u2026'
        self._wav_name_lbl.setText(name)
        H_avg_func = self._build_H_avg_func()
        if H_avg_func is not None:
            self._wav_player.set_filter_params(H_avg_func)

    def _on_wav_load_error(self, msg: str) -> None:
        self._wav_name_lbl.setText("Error loading")
        print(f"[wav] {{msg}}")

    def _build_H_avg_func(self):
        """Return a callable freq_array → complex_array for the average of selected nodes."""
        active = [(node, tf) for node, tf in OUTPUT_NODES.items()
                  if self.node_checks[node].isChecked()]
        if not active:
            return None
        n = len(active)
        def _H(freq):
            return sum(np.asarray(tf(freq), dtype=complex) for _, tf in active) / n
        return _H

    def _toggle_audio(self, checked: bool) -> None:
        if checked:
            self._update_audio_params()
            if self._src_wav.isChecked():
                if not self._wav_player.has_wav():
                    self._audio_btn.setChecked(False)
                    return
                if not self._wav_player.start():
                    self._audio_btn.setChecked(False)
                    return
            else:
                if not self._audio_player.start():
                    self._audio_btn.setChecked(False)
                    return
            self._audio_btn.setText("\u23f9 Stop")
            self._clip_timer.start()
        else:
            self._audio_btn.setText("\u25b6 Play")
            self._clip_timer.stop()
            self._audio_player.stop()
            self._wav_player.stop()
            self._clip_hold = 0
            self._clip_lbl.setStyleSheet(
                "background:#333; color:#666; border-radius:3px; font-weight:bold;")

    def _check_clip(self) -> None:
        """Called every 50 ms to update the clip indicator."""
        HOLD_TICKS = 10   # hold lit for 10 × 50 ms = 500 ms after last clip
        clipping = self._audio_player.clip_flag or self._wav_player.clip_flag
        self._audio_player.clip_flag = False
        self._wav_player.clip_flag   = False
        if clipping:
            self._clip_hold = HOLD_TICKS
        if self._clip_hold > 0:
            self._clip_lbl.setStyleSheet(
                "background:#ff2222; color:white; border-radius:3px; font-weight:bold;")
            self._clip_hold -= 1
        else:
            self._clip_lbl.setStyleSheet(
                "background:#333; color:#666; border-radius:3px; font-weight:bold;")

    def _update_audio_params(self) -> None:
        """Push current circuit response to both audio players.

        Called every time _plot_time() runs, so parameter changes from
        sliders, node checkboxes, or the f0 spinbox are heard immediately
        without stopping or restarting the streams.
        """
        f0     = self.f0_spin.value()
        BW     = _AudioPlayer.AUDIO_BW
        ns     = np.arange(1, int(BW / f0) + 1, 2).astype(float)
        fn     = ns * f0
        coeffs = (4.0 / np.pi) / ns

        H_sum    = np.zeros(len(ns), dtype=complex)
        n_active = 0
        for node, tf_func in OUTPUT_NODES.items():
            if not self.node_checks[node].isChecked():
                continue
            H_n = np.broadcast_to(np.asarray(tf_func(fn), dtype=complex), fn.shape)
            H_sum   += H_n
            n_active += 1
        H_avg = H_sum / n_active if n_active > 0 else np.ones(len(ns), dtype=complex)

        self._audio_player.set_params(f0, ns, coeffs, H_avg)

        H_avg_func = self._build_H_avg_func()
        if H_avg_func is not None:
            self._wav_player.set_filter_params(H_avg_func)

    def closeEvent(self, event):
        self._audio_player.stop()
        self._wav_player.stop()
        event.accept()


def main():
    parser = argparse.ArgumentParser(description="{title} frequency-response analyser")
    parser.add_argument('--ymin', type=float, default=-20.0, metavar='dB',
                        help='Y-axis minimum in dB (default: -20)')
    parser.add_argument('--ymax', type=float, default=12.0, metavar='dB',
                        help='Y-axis maximum in dB (default: 12)')
    args = parser.parse_args()

    app = QApplication(sys.argv)
    win = MainWindow(ymin=args.ymin, ymax=args.ymax)
    win.resize(1100, 700)
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
'''


# ── public entry point ────────────────────────────────────────────────────────

def generate(
    netlist: Netlist,
    transfer_functions: dict[str, str],   # {node: python_expr}
    output_path: Path,
    simplified_netlist: Netlist | None = None,
) -> None:
    """Write the complete analysis Python file to output_path."""

    title = output_path.stem

    # Default-value block
    default_lines = _component_defaults(netlist, simplified_netlist)
    defaults_block = '\n'.join(default_lines)

    # Sliders / recompute block
    sliders_block = _sliders_and_recompute(netlist, simplified_netlist)

    # Transfer-function functions
    tf_lines: list[str] = []
    for node in netlist.output_nodes:
        expr = transfer_functions.get(node, '0.0  # Maxima did not solve this node')
        tf_lines.extend(_tf_function(node, expr, netlist))
        tf_lines.append('')
    tf_block = '\n'.join(tf_lines)

    # Node map
    node_map_lines = [
        f"    '{node}': tf_{node.lower()},"
        for node in netlist.output_nodes
    ]
    node_map = '\n'.join(node_map_lines) + '\n'

    source = _UI_TEMPLATE.format(
        title=title,
        defaults=defaults_block,
        sliders_block=sliders_block,
        tf_functions=tf_block,
        node_map=node_map,
    )

    output_path.write_text(source, encoding='utf-8')
