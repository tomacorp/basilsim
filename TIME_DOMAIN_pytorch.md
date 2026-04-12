# Time-Domain Audio: Design and Implementation

## Goal

The time-domain view plays audio through the circuit's transfer function so
the effect of parameter changes can be heard in real time.  Two audio sources
are supported:

- **Tone** — a band-limited square wave synthesised at a user-chosen
  fundamental frequency f₀.
- **WAV file** — an arbitrary audio file, filtered by the circuit.

Both sources must update instantly and continuously as sliders are moved; there
must be no gap, click, or restart audible when a parameter changes.

---

## Transfer Function Evaluation

Both audio sources depend on evaluating the circuit transfer function H(s) over
an array of frequencies.  This is the most expensive operation triggered on
every slider move.

### Old approach: flat expanded polynomial

The symbolic solver produces a transfer function as a fully expanded rational
polynomial in `s = 2jπf`, for example:

```python
return (c1*c2*r3*s**5 + c1*c4*r3*s**5 + c2*r4*s**4 + ...) / (...)
```

A 5th-order gyrator EQ circuit with many component interactions can have
several hundred terms.  Every term is a separate numpy array multiplication
over the frequency grid — O(N_terms × N_freq) array operations per call.

### Current approach: polynomial coefficient grouping

`codegen.py` uses SymPy at code-generation time to group terms by their power
of `s`.  All terms contributing to the coefficient of `s⁵` are summed into a
single scalar Python expression; similarly for `s⁴`, `s³`, and so on.

The generated function becomes:

```python
def tf_vbl(freq):
    # Scalar sums — evaluated by Python using current global component values.
    # Slider changes are picked up automatically on every call.
    _n = [c1*c2*r3 + c1*c4*r3 + ...,  # s⁵ numerator coefficient
          c2*r4 + c3*r5 + ...,          # s⁴ numerator coefficient
          ...]
    _d = [...]
    s = 2j * np.pi * freq
    return np.polyval(_n, s) / np.polyval(_d, s)
```

Cost drops to O(N_degree × N_freq) array operations — six operations for a
5th-order circuit regardless of how many expanded terms the symbolically-solved
expression contained.

| | Eval on 1 025 pts | `_design_fir` (3 nodes) |
|---|---|---|
| Flat expression | ~3–4 ms | ~11 ms |
| Grouped polynomial | 0.09 ms | 0.28 ms |

---

## Tone Source: Harmonic Sum Synthesis

The tone source is described fully in `SQUAREWAVE_THEORY_pytorch.md`.  A
band-limited square wave is the finite Fourier series of odd harmonics up to
20 kHz.  The circuit response at each harmonic frequency is computed from the
symbolic transfer function, and the output is the imaginary part of the complex
phasor sum.  This is done sample-by-sample in the audio callback using a scalar
phase accumulator `φ` that advances by `2π f₀ / SR` per sample.

Because all harmonics are integer multiples of the fundamental phase, a change
in f₀ is glitch-free: the harmonics continue from wherever `φ` currently is.
A change in circuit parameters only changes the complex coefficients `ch[k]`;
the phase accumulator is unaffected.

---

## Audio Output: Approaches Evaluated

### playsound3 / afplay (rejected)

The first attempt used `playsound3` to play a synthesised WAV buffer.  On
macOS, `playsound3` delegates to `NSSound`, which requires the AppKit run loop.
Background Python threads do not have an AppKit run loop, so no audio was
produced silently.

The fallback was to shell out to `afplay` in a loop.  This worked but produced
an audible gap every time the loop restarted because the OS had to launch a new
process and re-open the audio device.  Parameter changes required stopping and
restarting the loop, adding another gap.

### sounddevice OutputStream (chosen)

`sounddevice` wraps PortAudio and provides a C-level callback that runs in a
dedicated audio thread with a real-time priority.  The callback is called once
per block (512 samples, ~10.7 ms at 48 kHz) and fills the output buffer
directly.  There is no process launch overhead and no loop boundary.

Parameter changes (f₀, slider values, output node selection) are written to
shared state under a `threading.Lock` and picked up by the next callback
invocation.  The audio is continuous; only the content changes.

---

## WAV Source: Approaches Evaluated

### Direct convolution (rejected)

A WAV file can be filtered by computing the full convolution of the file with
the circuit impulse response.  This gives the exact output but requires
recomputing the full convolution every time a slider moves.  For a 10-second
file at 48 kHz and a filter of useful length (~2000 taps), the convolution
is 10 × 10⁶ operations — too slow for real-time interaction.

### FFT of the whole file (rejected)

Alternatively, the file spectrum could be multiplied by H(f) and
inverse-transformed each time a parameter changes.  This is O(N log N) but
still operates on the entire file at once, and requires buffering the full
filtered output before playback can begin.

### FIR filter with overlap-add (chosen)

The circuit is LTI, so it can be approximated to any desired accuracy by an
FIR filter of sufficient length.  With a 2048-tap FIR, the frequency resolution
is 48 000 / 2048 ≈ 23.4 Hz — more than adequate for audio work.  The filter is
designed from the current slider values and applied block-by-block using the
overlap-add algorithm.  Each 512-sample block requires one small FFT rather
than touching the whole file.  When a slider moves, a new FIR is designed and
the filter is crossfaded to avoid clicks.

---

## FIR Filter Design: Frequency Sampling

The filter is designed by evaluating the transfer function on a uniform
frequency grid and inverse-transforming.

### Step 1 — Sample H(f) on a uniform grid

```
L      = 2048             (filter length)
freqs  = k · SR / L       for k = 0, 1, …, L/2
H[k]   = H_avg(freqs[k])  (complex, shape L/2 + 1)
```

`H_avg` is the average of the transfer functions for all currently selected
output nodes.  With polynomial coefficient grouping, each transfer function
evaluates via a single `np.polyval` call over the 1 025-point grid, completing
in under 0.1 ms for any circuit encountered in practice.

The one-sided spectrum `H[0..L/2]` is extended to the full two-sided spectrum
by Hermitian symmetry (required for a real impulse response):

```
H_full = [H[0], H[1], …, H[L/2], conj(H[L/2−1]), …, conj(H[1])]
       (length L)
```

### Step 2 — IFFT to get the impulse response

```
h_raw = real( IFFT(H_full) )    (length L, causal)
```

`H_full` is Hermitian symmetric, so the imaginary parts of `h_raw` are
numerically zero and discarded.

### Step 3 — Convert to a linear-phase (zero-phase-delay) filter

```
h = roll(h_raw, L/2)     (cyclic shift by L/2 samples)
```

After the shift the peak is centred at sample L/2 and the filter is symmetric,
giving exactly linear phase.

### Step 4 — Apply a Hann window

```
h *= hanning(L)
```

The window suppresses ripples between sampled H(f) values.  With L = 2048 the
Hann window's main lobe is ≈ 47 Hz wide, negligible for analogue circuit
roll-offs.

---

## Overlap-Add Convolution

For block size B = 512 and filter length L = 2048, an FFT of size M = 4096
(the next power of two ≥ B + L − 1 = 2559) is used:

```
X      = rfft(block, n=M)
H_FFT  = rfft(h, n=M)          (pre-computed)
y_full = irfft(X · H_FFT, n=M)
```

The first B samples are the output for this block.  The remaining L − 1
samples are accumulated in an overlap buffer.

---

## Filter Crossfade on Parameter Changes

When a slider moves a new FIR spectrum is computed.  Instead of switching
immediately — which would cause a click from the overlap buffer holding values
computed with the old filter — the filter spectra are blended using a
**first-order IIR (exponential moving average)** applied inside the audio
callback on every block:

```
H_smooth  +=  α · (H_target − H_smooth)
```

The convolution uses `H_smooth` rather than `H_target`.  No discrete state
machine, no reset counter.  Between any two consecutive blocks the change in
`H_smooth` is at most `α · |H_target − H_smooth|`, keeping the overlap buffer
consistent and the transition inaudible at any slider speed.

---

## Tone Synthesis: Torch Harmonic Path

At low fundamental frequencies the number of harmonics K can be large (K ≈ 250
at f₀ = 40 Hz).  The per-callback computation is a `(512, K)` matrix of
sinusoids.  The phasor form used for synthesis decomposes into real arithmetic:

```
Im[ ch[k] · exp(j·φ) ]  =  Re(ch[k]) · sin(φ)  +  Im(ch[k]) · cos(φ)
```

`sin` and `cos` are pure real operations — compatible with MPS (Apple Metal),
which does not support float64 or all complex tensor operations.

When `harm_phi.size ≥ _TORCH_HARM_THRESH` (default 16 384, ≈ K ≥ 32), the
callback uses the torch path:

```python
_ht  = _torch.as_tensor(harm_phi.astype(np.float32), device=_TORCH_DEVICE)
_chr = _torch.as_tensor(ch.real.astype(np.float32),  device=_TORCH_DEVICE)
_chi = _torch.as_tensor(ch.imag.astype(np.float32),  device=_TORCH_DEVICE)
y = (_chr * _torch.sin(_ht) + _chi * _torch.cos(_ht)).sum(dim=1).numpy(force=True)
```

For smaller arrays (high f₀, few harmonics) numpy is used directly — the tensor
transfer overhead would exceed the computation time.

Measured callback times on Apple M-series (MPS device):

| f₀ | K | harm_phi size | numpy | torch MPS |
|---|---|---|---|---|
| 440 Hz | 22 | 11 264 | 0.10 ms | (numpy used) |
| 100 Hz | 100 | 51 200 | 0.70 ms | 0.61 ms |
| 40 Hz  | 250 | 128 000 | 1.59 ms | 0.68 ms |

Audio callback budget: 10.7 ms.  Numpy is well within budget at all f₀; torch
provides headroom at very low fundamentals.

### Coefficient smoothing

The complex synthesis coefficients `_ch` are updated atomically once per slider
event.  To prevent audible discontinuities between blocks (from a sudden step in
amplitude or phase of a harmonic), `_ch_smooth` is tracked exclusively in the
callback thread and blended toward `_ch_target` per block using the same IIR
constant α:

```
_ch_smooth  +=  α · (_ch_target − _ch_smooth)
```

When f₀ changes, the length of `_ch` changes (different number of harmonics).
Blending between arrays of different lengths is not defined, so `_ch_smooth` is
reset to `_ch_target` on a dimension change.

---

## Constants Summary

| Constant | Value | Notes |
|---|---|---|
| `_FIR_L` | 2048 | Filter length (samples); freq res ≈ 23 Hz |
| `_OLA_M` | 4096 | Overlap-add FFT size (next pow-2 ≥ 2559) |
| `_SMOOTH_ALPHA` | 0.25 | IIR smoothing coefficient (τ ≈ 37 ms) |
| `_TORCH_HARM_THRESH` | 16 384 | Minimum harm_phi.size for torch path |
| `BLOCK_SIZE` | 512 | Audio callback block size (~10.7 ms) |
| `SAMPLE_RATE` | 48 000 | Output sample rate (Hz) |
