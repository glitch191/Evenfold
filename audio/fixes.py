"""Suggested fixes: what could be improved in a mix, and the processing that does it.

`suggest_fixes` turns the measurements of a track into suggestions the user can
accept or ignore, and `mix_warnings` lists problems that are better solved in
the mix than in mastering. `apply_fixes` runs only the accepted fixes, before
the loudness stage. A track with no accepted fix goes through untouched.
"""

from __future__ import annotations

import math
from collections.abc import Collection
from dataclasses import dataclass

import numpy as np
from scipy.ndimage import maximum_filter1d, uniform_filter1d
from scipy.signal import butter, sosfiltfilt

from .analysis import (
    FLOOR_DB,
    HARSH_BANDS,
    HARSH_FRAME_S,
    MixProfile,
    SpectrumProfile,
    TrackAnalysis,
    band_signal,
    frame_level_db,
    mid_level_db,
    spectrum_profile,
)
from .processing import EQ_FILTERS, EqBand, apply_eq

HARSHNESS = "harshness"
TONE = "tone"
LOW_END = "low_end"
FIX_ORDER = (LOW_END, HARSHNESS, TONE)      # processing order: each step hears the previous one's result

# Dynamic EQ: a band is turned down only while it is louder than its threshold (see HARSH_BANDS).
HARSH_SUGGEST_DB = 1.0            # suggest when the loudest 10 % of the track exceeds the threshold by this much
HARSH_AMOUNT = 0.4                # share of the excess that is removed
HARSH_MAX_CUT_DB = 1.5           # more than this made real mixes sound dull
HARSH_RELEASE_DB_PER_S = 40.0

# Usual tonal balance per analysis.TONE_BANDS, in dB relative to the mean of the bands.
# "electronic" comes from a commercial drum & bass master, with 2 dB more bass: matching its
# bass exactly took too much weight away.
STYLES: dict[str, str] = {"general": "Any style", "electronic": "Electronic, drum & bass"}
DEFAULT_STYLE = "general"
_TONE_TARGETS: dict[str, tuple[float, ...]] = {
    "general": (14.5, 5.0, -1.0, -7.0, -11.5),
    "electronic": (13.6, 4.6, 0.1, -6.4, -11.9),
}
_TONE_TOLERANCE_DB = {"general": 3.0, "electronic": 2.0}      # "any style" has to accept far more variety
TONE_AMOUNT = 0.5
TONE_MAX_GAIN_DB = 3.0

SUBSONIC_HZ = 20.0
MONO_BASS_HZ = 100.0
SUBSONIC_SUGGEST_DB = -15.0       # rumble below SUBSONIC_HZ, relative to the bass
WIDE_BASS_SUGGEST_DB = -12.0      # side level relative to mid level in the bass
DC_SUGGEST = 0.003

PHASE_WARNING_CORRELATION = 0.0
BALANCE_WARNING_DB = 1.5
SQUASHED_PLR_DB = 8.0
ALBUM_OUTLIER_DB = 4.0
ALBUM_OUTLIER_MIN_TRACKS = 3


@dataclass(frozen=True)
class Suggestion:
    kind: str
    title: str
    problem: str        # what was heard, in plain language
    action: str         # what accepting it does
    listen_at_s: float  # a moment where the fix is easy to hear


# ---------------------------------------------------------------------------
# Suggestions
# ---------------------------------------------------------------------------

def tone_bands(spectrum: SpectrumProfile, style: str) -> tuple[EqBand, ...]:
    """Gentle EQ moves (max ±3 dB) for the bands that fall outside the style's usual range."""
    if np.any(spectrum.band_db <= FLOOR_DB + 20):
        return ()           # nearly silent, or missing a whole part of the spectrum
    style = style if style in STYLES else DEFAULT_STYLE
    deviation = spectrum.band_db - spectrum.band_db.mean() - np.array(_TONE_TARGETS[style])
    bands = []
    for (kind, freq, q, label), off in zip(EQ_FILTERS, deviation):
        if abs(off) > _TONE_TOLERANCE_DB[style]:
            gain = float(np.clip(-off * TONE_AMOUNT, -TONE_MAX_GAIN_DB, TONE_MAX_GAIN_DB))
            bands.append(EqBand(kind, freq, q, round(gain, 2), label))
    return tuple(bands)


def _low_end_problems(mix: MixProfile) -> list[str]:
    problems = []
    if mix.subsonic_db > SUBSONIC_SUGGEST_DB:
        problems.append("There is rumble too low to be heard, which uses up volume for nothing.")
    if mix.bass_width_db > WIDE_BASS_SUGGEST_DB:
        problems.append("The bass is spread in stereo, which makes it weaker on many speakers.")
    if mix.dc_offset > DC_SUGGEST:
        problems.append("The waveform is off-center, which wastes headroom.")
    return problems


def suggest_fixes(analysis: TrackAnalysis, style: str = DEFAULT_STYLE) -> list[Suggestion]:
    mix = analysis.mix
    if mix is None or not math.isfinite(analysis.measurements.lufs):
        return []
    loudest_s = _loudest_moment(analysis)
    suggestions = []
    if mix.harsh_excess_db >= HARSH_SUGGEST_DB:
        lo, hi = HARSH_BANDS[mix.harsh_band][:2]
        suggestions.append(Suggestion(
            HARSHNESS, "Soften harsh highs",
            f"The highs between {lo / 1000:g} and {hi / 1000:g} kHz are strong for much of the track, "
            "which can sound harsh or tiring.",
            f"Turns them down by up to {HARSH_MAX_CUT_DB:g} dB, only while they stick out.",
            mix.harsh_at_s,
        ))
    bands = tone_bands(analysis.spectrum, style)
    if bands:
        strong = [b.label.lower() for b in bands if b.gain_db < 0]
        weak = [b.label.lower() for b in bands if b.gain_db > 0]
        parts = [f"a lot of {' and '.join(strong)}"] if strong else []
        parts += [f"little {' and '.join(weak)}"] if weak else []
        suggestions.append(Suggestion(
            TONE, "Balance the tone",
            f"Compared with the usual balance for this style, this track has {' but '.join(parts)}.",
            f"Gentle EQ: {', '.join(b.description for b in bands)}.",
            loudest_s,
        ))
    problems = _low_end_problems(mix)
    if problems:
        suggestions.append(Suggestion(
            LOW_END, "Clean up the low end", " ".join(problems),
            f"Removes what is below {SUBSONIC_HZ:g} Hz and centers the bass below {MONO_BASS_HZ:g} Hz.",
            loudest_s,
        ))
    return suggestions


def _loudest_moment(analysis: TrackAnalysis) -> float:
    curve = analysis.momentary
    hop = analysis.fmt.duration_s / max(1, curve.size)
    size = max(1, int(8.0 / hop)) if hop > 0 else 1
    smooth = uniform_filter1d(np.asarray(curve, dtype=np.float64), size, mode="nearest")
    return max(0.0, float(np.argmax(smooth)) * hop - 4.0)


def mix_warnings(analysis: TrackAnalysis) -> list[str]:
    """Problems the app reports but doesn't touch, because they belong in the mix."""
    mix, m = analysis.mix, analysis.measurements
    if mix is None or not math.isfinite(m.lufs):
        return []
    warnings = []
    if mix.correlation < PHASE_WARNING_CORRELATION:
        warnings.append("The left and right channels partly cancel each other: some sounds may disappear on a phone "
                        "or a mono speaker. Look for a stereo widener or an inverted channel in your mix.")
    if abs(mix.balance_db) >= BALANCE_WARNING_DB:
        side = "left" if mix.balance_db > 0 else "right"
        warnings.append(f"The {side} side is {abs(mix.balance_db):.1f} dB louder than the other. "
                        "If that isn't on purpose, check the panning in your mix.")
    if m.true_peak_db - m.lufs < SQUASHED_PLR_DB:
        warnings.append("This track is already heavily compressed. An export without a limiter or compressor on the "
                        "master would give mastering more to work with.")
    return warnings


def album_outlier_warning(analysis: TrackAnalysis, album: list[TrackAnalysis]) -> str | None:
    """Tell when a track is much brighter or darker than the rest of the album."""
    others = [a for a in album if a is not analysis]
    if len(others) + 1 < ALBUM_OUTLIER_MIN_TRACKS:
        return None

    def brightness(a: TrackAnalysis) -> float:
        bands = a.spectrum.band_db
        return float(bands[3:].mean() - bands[1:3].mean())

    off = brightness(analysis) - float(np.median([brightness(a) for a in others]))
    if abs(off) < ALBUM_OUTLIER_DB:
        return None
    return (f"This track sounds clearly {'brighter' if off > 0 else 'darker'} than the rest of the album. "
            "Tone matching (Advanced Settings) can bring it closer.")


# ---------------------------------------------------------------------------
# Processing
# ---------------------------------------------------------------------------

def soften_harshness(audio: np.ndarray, samplerate: int) -> tuple[np.ndarray, float]:
    """Dynamic EQ on HARSH_BANDS. Returns the audio and the deepest cut in dB.

    Each band is extracted without phase shift and only its excess is subtracted,
    so the audio is unchanged wherever a band stays under its threshold.
    """
    frame = max(1, int(round(HARSH_FRAME_S * samplerate)))
    mid = mid_level_db(audio, samplerate)
    out = audio
    deepest = 0.0
    for lo, hi, threshold in HARSH_BANDS:
        if hi >= samplerate * 0.45 or not math.isfinite(mid):
            continue
        band = band_signal(audio, samplerate, lo, hi)
        excess = frame_level_db(band, frame) - mid - threshold
        cut = np.clip(excess * HARSH_AMOUNT, 0.0, HARSH_MAX_CUT_DB)
        if cut.size == 0 or cut.max() < 0.1:
            continue
        cut = _smooth_cut(cut)
        deepest = max(deepest, float(cut.max()))
        centers = (np.arange(cut.size) + 0.5) * frame
        gain = 10.0 ** (-np.interp(np.arange(audio.shape[0]), centers, cut) / 20.0)
        band *= (1.0 - gain)[:, None]
        out = out - band
    return out, deepest


def _smooth_cut(cut: np.ndarray) -> np.ndarray:
    """Open one frame early, then let go gradually so the highs don't flutter."""
    held = maximum_filter1d(cut, 3, mode="nearest")
    step = HARSH_RELEASE_DB_PER_S * HARSH_FRAME_S
    ramp = np.arange(held.size) * step          # linear decay = running maximum on a tilted curve
    released = np.maximum.accumulate(held + ramp) - ramp
    return uniform_filter1d(released, 3, mode="nearest")


def clean_low_end(audio: np.ndarray, samplerate: int) -> np.ndarray:
    """Remove DC and subsonic rumble; in stereo files, center the bass."""
    out = sosfiltfilt(butter(2, SUBSONIC_HZ, "high", fs=samplerate, output="sos"), audio, axis=0)
    if audio.shape[1] == 2:
        side = (out[:, 0] - out[:, 1]) / 2.0
        low = sosfiltfilt(butter(2, MONO_BASS_HZ, "low", fs=samplerate, output="sos"), side)
        out[:, 0] -= low
        out[:, 1] += low
    return out


def apply_fixes(audio: np.ndarray, samplerate: int, kinds: Collection[str],
                style: str = DEFAULT_STYLE) -> tuple[np.ndarray, tuple[str, ...]]:
    """Apply the accepted fixes. Returns the audio and a plain-language line per fix.

    The tone is measured after the other fixes, so highs that were already
    softened aren't turned down twice.
    """
    lines = []
    for kind in FIX_ORDER:
        if kind not in kinds:
            continue
        if kind == LOW_END:
            audio = clean_low_end(audio, samplerate)
            lines.append("Low end cleaned up: rumble removed and bass centered.")
        elif kind == HARSHNESS:
            audio, deepest = soften_harshness(audio, samplerate)
            if deepest:
                lines.append(f"Harsh highs softened by up to {deepest:.1f} dB, only where they stuck out.")
        elif kind == TONE:
            bands = tone_bands(spectrum_profile(audio, samplerate), style)
            if bands:
                audio = apply_eq(audio, samplerate, bands)
                lines.append(f"Tone balanced ({', '.join(b.description for b in bands)}).")
    return audio, tuple(lines)
