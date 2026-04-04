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
    slider_lines = ['_SLIDERS = {']
    for s in netlist.sliders:
        var = s.param.lower()
        default = netlist.params.get(s.param, netlist.params.get(s.param.upper(), s.min_val))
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

def _tf_function(node: str, python_expr: str, netlist: Netlist) -> list[str]:
    """Return lines for one transfer-function function."""
    func_name = f'tf_{node.lower()}'
    lines: list[str] = []
    lines.append(f'def {func_name}(freq):')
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
import sys
import numpy as np
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget,
    QVBoxLayout, QHBoxLayout, QCheckBox,
    QLabel, QDoubleSpinBox, QPushButton,
    QScrollArea, QFrame, QSlider, QGridLayout,
    QRadioButton, QButtonGroup, QStackedWidget,
)
from PySide6.QtCore import Qt
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure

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
        td_layout.addWidget(QLabel("Square wave f\u2080 (Hz):"))
        self.f0_spin = QDoubleSpinBox()
        self.f0_spin.setRange(40.0, 2000.0)
        self.f0_spin.setDecimals(1)
        self.f0_spin.setSingleStep(1.0)
        self.f0_spin.setValue(440.0)
        td_layout.addWidget(self.f0_spin)
        td_layout.addStretch()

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
        BW        = 48_000.0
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

    def _update_visibility(self):
        self._plot()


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
