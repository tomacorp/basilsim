# Time-Domain Response: Band-Limited Square Wave Algorithm

## The Signal

A band-limited square wave at fundamental frequency f₀ with bandwidth B is the
finite Fourier series containing only the odd harmonics up to B:

```
x(t) = (4/π) Σ (1/n) sin(2π n f₀ t)    for odd n, n·f₀ ≤ B
```

With B = 48 kHz (CD-quality bandwidth), the number of harmonics K is:

| f₀      | K (harmonics) |
|---------|--------------|
| 40 Hz   | 600          |
| 100 Hz  | 240          |
| 440 Hz  | 54           |
| 1 kHz   | 24           |
| 2 kHz   | 12           |

## Applying the Transfer Function

The circuit has a linear time-invariant transfer function H(s) evaluated on the
imaginary axis at each harmonic frequency fₙ = n·f₀:

```
H_n = H(j · 2π · fₙ)
```

Because the system is LTI, each sinusoidal component passes through
independently.  The input component `(4/π/n) sin(2π fₙ t)` is the imaginary
part of the complex exponential `(4/π/n) exp(j 2π fₙ t)`.  The output
component is therefore:

```
y_n(t) = Im[ (4/π/n) · H_n · exp(j 2π fₙ t) ]
```

Summing all harmonics gives the total steady-state output:

```
y(t) = Im[ Σ_n  (4/π/n) · H_n · exp(j 2π fₙ t) ]
```

Equivalently, expanding `H_n = Re(H_n) + j·Im(H_n)`:

```
y(t) = Σ_n (4/π/n) [ Re(H_n)·sin(2π fₙ t) + Im(H_n)·cos(2π fₙ t) ]
```

## NumPy Implementation

```python
BW = 48_000.0          # bandwidth (Hz)
N_PERIODS = 2          # periods to display
N_POINTS  = 1000       # time samples

# Odd harmonic indices whose frequency ≤ BW
ns     = np.arange(1, int(BW / f0) + 1, 2)      # shape (K,)
fn     = ns * f0                                  # harmonic frequencies (Hz)

# Time axis: N_PERIODS full periods
t      = np.linspace(0.0, N_PERIODS / f0, N_POINTS, endpoint=False)

# Phase matrix — shape (N_POINTS, K)
phase  = 2.0 * np.pi * fn[np.newaxis, :] * t[:, np.newaxis]

# Fourier coefficients: (4/π) · (1/n)
coeffs = (4.0 / np.pi) / ns                      # shape (K,)

# Band-limited square wave input
x      = (coeffs * np.sin(phase)).sum(axis=1)    # shape (N_POINTS,)

# Evaluate transfer function at harmonic frequencies
H_n    = np.broadcast_to(
             np.asarray(tf_func(fn), dtype=complex), fn.shape
         )                                         # shape (K,)

# Output: imaginary part of the phasor sum
y      = ((coeffs * H_n)[np.newaxis, :] * np.exp(1j * phase)) \
             .sum(axis=1).imag                    # shape (N_POINTS,)
```

The `np.broadcast_to` guard handles transfer functions that return a Python
scalar (e.g. a constant gain), broadcasting it to the full harmonic array.

## Computational Cost

The dominant step is building the `(N_POINTS, K)` complex phase matrix and
summing it.  At the worst case (f₀ = 40 Hz, K = 600):

- Phase matrix: 1 000 × 600 = 600 000 elements
- Memory: ~9.6 MB (complex128)
- Arithmetic: ~1.2 M complex multiply-adds

This is completed in well under 10 ms on any modern CPU, enabling continuous
smooth updates as sliders are moved.  No FFT, no windowing, and no spectral
leakage artefacts — the result is the exact steady-state response to the
band-limited square wave.

## Why No FFT?

An FFT-based approach would require:

1. Synthesising the band-limited square wave at an appropriate sample rate
2. Computing H(f) on a uniform frequency grid
3. Multiplying spectra and inverse-transforming

This introduces choices about sample rate, FFT length, and windowing, and
produces a transient at t = 0 because the IFFT result is circular.  The
harmonic sum method avoids all of these: it computes the **steady-state**
response directly, requires no sample-rate decision, and the result is
continuous and exact.
