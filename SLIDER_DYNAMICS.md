# Slider Dynamics: Preventing Clicks During Fast Parameter Changes

## The Problem

When a slider is moved quickly, the audio produces audible clicks.  The root
cause differs between the two audio sources.

**WAV player (`_WavPlayer`):** `set_filter_params` is called on every slider
event via `_on_slider_changed → _plot → _plot_time → _update_audio_params`.
The previous implementation used a discrete 4-block crossfade (N_FADE).  If a
new `set_filter_params` call arrived before the fade completed, `H_FFT_prev`
was overwritten with a partially-faded intermediate spectrum and the fade
counter reset.  More critically, the **overlap buffer** held values computed
with the old filter.  When `H_cur` jumped to a new value, the pending tail
samples were inconsistent with the new filter, producing a discontinuity at the
next block boundary.

**Tone player (`_AudioPlayer`):** The complex synthesis coefficients `_ch` were
updated atomically once per slider event.  The callback read the latest `_ch`
once at the start of each block and used it for the entire block.  When `_ch`
changed substantially between blocks — a resonant peak shifting in frequency,
for example — the output amplitude and phase of each harmonic stepped
discontinuously at the block boundary, audible as a click.

## Why Some Parameters Click More Than Others

The perceptual impact of a parameter change is proportional to how much the
circuit's frequency response changes, especially in the 1–4 kHz region where
the ear is most sensitive:

```
sensitivity(p) ≈ max over f of  |H(f, p + δ) − H(f, p)|
```

**High sensitivity** — components that set a resonant or cutoff frequency,
such as a capacitor C in an RC circuit (f_c ∝ 1/RC).  A 10% change in C
shifts the peak by roughly 1.5 semitones, which is clearly audible.  EQ
circuits with sharp gyrator resonances are particularly sensitive because the
peak is tall and narrow; a small parameter change moves it across several
frequency bins simultaneously.

**Low sensitivity** — plain gain resistors that only scale magnitude without
shifting any spectral feature, or components whose effect is confined to
frequencies well outside the audible range.

---

## Approaches Considered

### Visible slider rate-limiting

Clamp how fast the slider value advances toward the mouse position.  The slider
visually lags behind the cursor, giving the user a clear indication that the
rate is being limited.

**Rejected.**  The visible lag is distracting and disrupts fine adjustments.
The user's hand position no longer corresponds to the displayed parameter
value, making it hard to land on a specific setting.

### Adaptive fade length (N_FADE scaled by ΔH)

Compute `delta = max |H_new − H_old|` when a new filter is queued and set
N_FADE proportionally to delta so that larger changes get more blending time.

**Rejected.**  Rapid slider movement still causes multiple overlapping fades
that interrupt each other before any individual fade completes.  Scaling
N_FADE can reduce clicks in moderate use but does not eliminate them in fast
use.  It also does not fix the overlap buffer mismatch, which is the primary
source of clicks in the WAV player.

### GUI-side throttle

Limit `set_filter_params` calls to at most one per T ms using a QTimer, so
that the audio filter only updates after each fade has had time to complete.
For clicks to be eliminated, T must be at least N_FADE × block_duration
≈ 43 ms.

**Rejected as a standalone fix.**  A 43 ms minimum delay between a slider move
and an audible change is perceptible as sluggishness, particularly on sharp
resonant circuits where the effect of moving a slider is obvious and
immediate feedback is expected.

---

## Approach Taken: Per-Block IIR Spectrum Smoothing

The discrete crossfade is replaced with a **first-order IIR (exponential
moving average) applied to the filter spectrum inside the audio callback on
every block**.

On each callback invocation the smoothed spectrum advances toward the current
target by a fixed fraction α:

```
H_smooth  +=  α · (H_target − H_smooth)
```

The convolution uses `H_smooth` rather than `H_target`.

### Why this eliminates clicks

The filter spectrum never jumps.  Between any two consecutive blocks the change
in H_smooth is at most `α · |H_target − H_smooth|`, which is small for any
reasonable α.  Because consecutive blocks use nearly identical filters, the
overlap buffer tail from the previous block (computed with H_smooth[n−1]) is a
good approximation of the contribution needed by the current block (computed
with H_smooth[n]).  The residual error is O(α · |ΔH|) and is inaudible.

No matter how rapidly the GUI thread updates `H_target`, the audio thread only
ever sees a smoothly varying H_smooth.  Interrupted fades, reset counters, and
overlap buffer mismatches are impossible because there is no discrete state
machine — just a continuously running IIR.

### Smoothing constant α

Block duration B/SR = 512/48000 ≈ 10.7 ms.  The time constant τ relates to α
by:

```
α = 1 − exp(−B / (SR · τ))
```

| α    | τ      | Blocks to 95% |
|------|--------|---------------|
| 0.41 | 20 ms  | 2.0           |
| 0.25 | 37 ms  | 3.5           |
| 0.19 | 50 ms  | 5.5           |

**α = 0.25** was chosen.  It gives a time constant of approximately 37 ms.
Two consecutive slider events at a 60 Hz display rate arrive 16 ms apart;
with τ = 37 ms their contributions overlap smoothly rather than stacking as
discrete steps.  The response still feels immediate for slow, deliberate
slider moves.

### Tone player (`_AudioPlayer`)

The same approach smooths `_ch_smooth` toward `_ch_target` per block.
`_ch_smooth` is owned exclusively by the callback thread, so no lock is
needed.

When f0 changes, the number of harmonics (the length of `_ch`) changes.
Smooth blending between arrays of different lengths is not defined, so
`_ch_smooth` is reset to `_ch_target` on a dimension change.  A step in
harmonic count is an inherent discontinuity; it cannot be smoothed.  In
practice, f0 changes from the MIDI spinbox are incremented one semitone at
a time, and the resulting click is brief and expected.

### Scope of changes

The smoothing logic runs entirely within the audio callbacks
(`_AudioPlayer._callback` and `_WavPlayer._callback`).  The GUI thread
continues to call `set_filter_params` / `set_params` on every slider event
with no rate limiting; the audio thread absorbs any update rate gracefully.
No GUI changes were required.
