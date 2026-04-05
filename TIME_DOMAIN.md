# Time-Domain Audio: Design History and FIR Filter Implementation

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

## Tone Source: Harmonic Sum Synthesis

The tone source is described fully in `SQUAREWAVE_THEORY.md`.  A band-limited
square wave is the finite Fourier series of odd harmonics up to 20 kHz.  The
circuit response at each harmonic frequency is computed from the symbolic
transfer function, and the output is the imaginary part of the complex phasor
sum.  This is done sample-by-sample in the audio callback using a scalar phase
accumulator `φ` that advances by `2π f₀ / SR` per sample.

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
output nodes.  Each transfer function is evaluated via a numpy expression
`s = 2j·π·freq` with freq broadcast over the whole array, so the 1025-point
evaluation is vectorised and completes in under a millisecond for any circuit
encountered in practice.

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
numerically zero and discarded.  The causal impulse response has its peak at
sample 0; in the frequency domain this corresponds to a linear phase ramp.

### Step 3 — Convert to a linear-phase (zero-phase-delay) filter

A causal FIR has group delay `(L−1)/2` samples.  For audio monitoring this
delay is acceptable, but the impulse response is more compact when expressed as
a **zero-phase** (centred) form:

```
h = roll(h_raw, L/2)     (cyclic shift by L/2 samples)
```

After the shift the peak is centred at sample L/2 and the filter is symmetric,
giving exactly linear phase.

### Step 4 — Apply a Hann window

The frequency-sampling method produces a filter whose frequency response passes
exactly through the sampled values but ripples between them.  The Hann window
suppresses these ripples by tapering the impulse response to zero at both ends:

```
h *= hanning(L)
```

The window acts as an interpolation kernel in the frequency domain: the
resulting frequency response is the convolution of the ideal sampled response
with the Hann window's DTFT, which is a smooth raised-cosine shape.  This
means the actual filter response is a smooth interpolation between the sampled
H(f) values — the filter never exhibits the sharp transitions that would arise
from rectangular truncation.

The trade-off is a slight broadening of sharp features in H(f).  With L = 2048
the Hann window's main lobe is ≈ 47 Hz wide, which is negligible for the
broad resonances and roll-offs typical of analogue circuits.

---

## Overlap-Add Convolution

Processing the WAV in real time requires filtering each 512-sample block
independently without boundary artefacts.

For block size B = 512 and filter length L = 2048, the linear convolution of
one block with h has length B + L − 1 = 2559.  An FFT of size M = 4096
(the next power of two ≥ 2559) is used:

```
X      = rfft(block, n=M)
H_FFT  = rfft(h, n=M)          (pre-computed, length M/2 + 1)
y_full = irfft(X · H_FFT, n=M) (length M, valid part is B + L − 1 = 2559)
```

The first B samples of `y_full` are the output for this block.  The remaining
L − 1 = 2047 samples ("the tail") overlap with future blocks.  An
**overlap buffer** of length L − 1 accumulates these tails:

```
y_out  = y_full[:B]   + overlap[:B]        # output this block
new_ov = zeros(L - 1)
new_ov[:L - 1 - B]  = overlap[B:]          # slide unspent tail forward
new_ov              += y_full[B : B+L-1]   # add this block's new tail
overlap              = new_ov
```

The slide step carries forward any tail energy from previous blocks that has
not yet been emitted.  This is the standard overlap-add algorithm; no input
samples are discarded or repeated.

---

## Filter Crossfade on Parameter Changes

When a slider moves, a new FIR is designed from the updated transfer function.
Switching immediately to the new filter would cause a click because the overlap
buffer was computed with the old filter coefficients.

Instead, the new and old filter spectra are **linearly interpolated** in the
frequency domain over N_FADE = 4 consecutive blocks (≈ 43 ms):

```
alpha  = 1 − fade_left / N_FADE       (0 → 1 over the fade)
H_use  = (1 − alpha) · H_prev + alpha · H_cur
```

This blends the complex frequency-domain representations directly.  Because the
interpolation is linear in the spectrum, intermediate values of `H_use`
correspond to physically plausible transfer functions (weighted combinations of
two LTI systems), and the transition is inaudible at typical slider speeds.
After N_FADE blocks `H_prev` is discarded and `H_cur` is used exclusively.

---

## Constants Summary

| Constant    | Value | Notes                                      |
|-------------|-------|--------------------------------------------|
| `_FIR_L`    | 2048  | Filter length (samples); freq res ≈ 23 Hz  |
| `_OLA_M`    | 4096  | Overlap-add FFT size (next pow-2 ≥ 2559)   |
| `_N_FADE`   | 4     | Crossfade blocks on filter update (≈ 43 ms)|
| `BLOCK_SIZE`| 512   | Audio callback block size (~10.7 ms)       |
| `SAMPLE_RATE`| 48 000| Output sample rate (Hz)                   |
