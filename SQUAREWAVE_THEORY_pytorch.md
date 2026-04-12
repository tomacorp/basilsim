# Time-Domain Response: Band-Limited Square Wave Algorithm

## The Signal

A band-limited square wave at fundamental frequency f₀ with bandwidth B is the
finite Fourier series containing only the odd harmonics up to B:

```
x(t) = (4/π) Σ (1/n) sin(2π n f₀ t)    for odd n, n·f₀ ≤ B
```

With B = 20 kHz (audio bandwidth cap), the number of harmonics K is:

| f₀      | K (harmonics) |
|---------|--------------|
| 40 Hz   | 250          |
| 100 Hz  | 100          |
| 440 Hz  | 22           |
| 1 kHz   | 10           |
| 2 kHz   | 5            |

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

Expanding `H_n = Re(H_n) + j·Im(H_n)` and `exp(jφ) = cos(φ) + j·sin(φ)`:

```
y(t) = Σ_n (4/π/n) [ Re(H_n)·sin(2π fₙ t) + Im(H_n)·cos(2π fₙ t) ]
```

This second form separates into real sin and cos terms.  It is mathematically
equivalent to the imaginary-part form and is the basis of the torch path.

## NumPy Implementation

Used when torch is unavailable or the harmonic count is below the threshold.

```python
BW = 20_000.0          # bandwidth (Hz)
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

# Output: imaginary part of the phasor sum (complex form)
y      = ((coeffs * H_n)[np.newaxis, :] * np.exp(1j * phase)) \
             .sum(axis=1).imag                    # shape (N_POINTS,)
```

## Torch Implementation (real-arithmetic path)

Used in the audio callback when `harm_phi.size ≥ _TORCH_HARM_THRESH`.  The
`exp(j·φ)` operation on a complex array is replaced by separate `sin` and `cos`
calls on real float32 arrays, which are supported on all torch devices including
MPS (Apple Metal).

The coefficients `ch[k] = (4/π/n) · H_n` are pre-computed complex values.
Splitting into real and imaginary parts and applying the sin/cos decomposition:

```
Im[ ch[k] · exp(j·φ) ]  =  Re(ch[k])·sin(φ)  +  Im(ch[k])·cos(φ)
```

Audio callback implementation:

```python
# harm_phi shape: (frames, K) — fundamental phase scaled to each harmonic
harm_phi = ns[np.newaxis, :] * phi_s[:, np.newaxis]

if _torch is not None and harm_phi.size >= _TORCH_HARM_THRESH:
    # Transfer arrays to device as float32 (MPS requires float32)
    _ht  = _torch.as_tensor(harm_phi.astype(np.float32), device=_TORCH_DEVICE)
    _chr = _torch.as_tensor(ch.real.astype(np.float32),  device=_TORCH_DEVICE)
    _chi = _torch.as_tensor(ch.imag.astype(np.float32),  device=_TORCH_DEVICE)
    # Pure real arithmetic: vectorised sin/cos on (frames, K) tensors
    y = (_chr * _torch.sin(_ht) + _chi * _torch.cos(_ht)) \
            .sum(dim=1).numpy(force=True)          # shape (frames,)
else:
    y = (ch[np.newaxis, :] * np.exp(1j * harm_phi)).sum(axis=1).imag
```

The `.numpy(force=True)` call copies the result from the compute device back to
CPU memory.  On MPS this is approximately 0.05–0.1 ms.

## Transfer Function Evaluation at Harmonic Frequencies

`tf_func(fn)` is called with `fn = ns * f0`, an array of K harmonic
frequencies.  With polynomial coefficient grouping (see `TIME_DOMAIN_pytorch.md`
and `README_pytorch.md`), this evaluates to:

```python
_n = [scalar_coeff_5, scalar_coeff_4, ..., scalar_coeff_0]
_d = [...]
s = 2j * np.pi * fn           # shape (K,) complex
np.polyval(_n, s) / np.polyval(_d, s)
```

Cost is O(N_degree × K) — six array multiplications for a 5th-order circuit,
regardless of how many hundreds of terms the original symbolic expression
contained.

## Computational Cost

| Step | numpy (f₀=40 Hz, K=250) | torch MPS (f₀=40 Hz, K=250) |
|---|---|---|
| TF eval on K harmonics | ~0.02 ms | — |
| Outer product + sin/cos + sum | 1.59 ms | 0.68 ms |
| Total per audio block | ~1.6 ms | ~0.7 ms |
| Callback budget | 10.7 ms | 10.7 ms |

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

## Threshold Rationale

`_TORCH_HARM_THRESH = 16 384` corresponds to `frames × K = 512 × 32`, i.e.
approximately K ≥ 32 harmonics (f₀ ≲ 300 Hz).  Below this size the overhead of
numpy-to-device transfer and device synchronisation exceeds the computation
saving.  Above it, MPS vector throughput outweighs the transfer cost.

The threshold is a constant in the generated program and can be adjusted to
suit a particular machine by editing it directly.
