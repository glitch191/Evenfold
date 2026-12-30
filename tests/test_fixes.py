"""Checks of the suggested fixes: detection, processing and opt-in behaviour.

    python -m pytest tests/test_fixes.py -q
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from audio.analysis import SourceFormat, analyze_audio, band_signal, integrated_loudness, spectrum_profile
from audio.batch import TrackJob, run_batch
from audio.fixes import (
    FIX_ORDER,
    GLUE,
    GLUE_MAX_CUT_DB,
    HARSH_MAX_CUT_DB,
    HARSHNESS,
    LOW_END,
    TONE,
    TONE_MAX_GAIN_DB,
    WARMTH,
    WIDTH,
    WIDTH_MAX_GAIN_DB,
    apply_fixes,
    clean_low_end,
    glue,
    mix_warnings,
    soften_harshness,
    suggest_fixes,
    tone_bands,
    warm,
    widen,
)
from audio.processing import MasteringSettings

SR = 44100


def _band_noise(rng, seconds: float, lo: float, hi: float, level_db: float) -> np.ndarray:
    x = band_signal(rng.standard_normal((int(seconds * SR), 1)), SR, lo, hi)
    return x / np.sqrt(np.mean(x ** 2)) * 10 ** (level_db / 20)


def _mix(highs_db: float, seconds: float = 12.0, burst: bool = False) -> np.ndarray:
    """Bass, mids and highs with controlled levels, as mono content in a stereo file."""
    rng = np.random.default_rng(3)
    highs = _band_noise(rng, seconds, 5000, 9000, highs_db)
    if burst:
        highs[: highs.shape[0] // 2] *= 0.01
    x = _band_noise(rng, seconds, 40, 120, -18) + _band_noise(rng, seconds, 250, 1800, -24) + highs
    return np.repeat(x, 2, axis=1)


def _analyze(audio: np.ndarray):
    return analyze_audio(audio, SourceFormat("x.wav", SR, audio.shape[1], audio.shape[0], "FLOAT", "WAV"))


def _kinds(audio: np.ndarray, style: str = "general") -> list[str]:
    return [s.kind for s in suggest_fixes(_analyze(audio), style)]


def _rms_db(x: np.ndarray) -> float:
    return 10 * np.log10(np.mean(x ** 2))


def test_harshness_is_detected_only_when_present():
    assert HARSHNESS in _kinds(_mix(-20))
    assert HARSHNESS not in _kinds(_mix(-40))


def test_harsh_fix_acts_only_where_the_highs_stick_out():
    x = _mix(-20, burst=True)
    y, deepest = soften_harshness(x, SR)
    assert 1.0 < deepest <= HARSH_MAX_CUT_DB + 1e-9
    half = x.shape[0] // 2
    np.testing.assert_allclose(y[: half - SR], x[: half - SR], atol=1e-9)        # calm part untouched
    before, after = (_rms_db(band_signal(v, SR, 5000, 9000)[half + SR:]) for v in (x, y))
    assert -HARSH_MAX_CUT_DB - 0.1 < after - before < -1.0
    low_before, low_after = (_rms_db(band_signal(v, SR, 100, 1000)) for v in (x, y))
    assert abs(low_after - low_before) < 0.05


def test_low_end_fix_centers_bass_and_removes_dc():
    t = np.arange(6 * SR) / SR
    bass = 0.2 * np.sin(2 * np.pi * 50 * t)
    x = np.stack([bass, -0.5 * bass], axis=1) + _mix(-40, 6.0) + 0.01
    assert LOW_END in _kinds(x)
    y = clean_low_end(x, SR)
    assert LOW_END not in _kinds(y)
    assert np.max(np.abs(y.mean(axis=0))) < 0.001        # from 0.01
    np.testing.assert_allclose(y.sum(axis=1)[SR:-SR].std(), (x.sum(axis=1))[SR:-SR].std(), rtol=0.05)


def test_tone_moves_are_bounded_and_go_the_right_way():
    bands = tone_bands(spectrum_profile(_mix(-14), SR), "electronic")
    assert bands and all(abs(b.gain_db) <= TONE_MAX_GAIN_DB for b in bands)
    assert next(b for b in bands if b.label == "Air").gain_db < 0


def test_warnings_for_phase_and_balance():
    mono = _mix(-30)[:, 0]
    inverted = " ".join(mix_warnings(_analyze(np.stack([mono, -mono], axis=1))))
    assert "cancel" in inverted
    tilted = " ".join(mix_warnings(_analyze(np.stack([mono, 0.7 * mono], axis=1))))
    assert "left side" in tilted


@pytest.mark.parametrize("channels", [1, 2, 6])
@pytest.mark.parametrize("samplerate", [8000, 96000])
def test_every_layout_and_rate_is_accepted(channels, samplerate):
    x = np.random.default_rng(1).standard_normal((2 * samplerate, channels)) * 0.1
    analyze_audio(x, SourceFormat("x.wav", samplerate, channels, x.shape[0], "FLOAT", "WAV"))
    y, _ = apply_fixes(x, samplerate, FIX_ORDER)
    assert y.shape == x.shape and np.isfinite(y).all()


def _stereo(side_db: float) -> np.ndarray:
    """_mix with a side signal, side_db below the mid, in the mids and highs."""
    mid = _mix(-30)
    side = band_signal(np.random.default_rng(5).standard_normal((mid.shape[0], 1)), SR, 300, 10000)[:, 0]
    wanted = _rms_db(band_signal(mid[:, :1], SR, 300, 10000)) + side_db
    side *= 10 ** ((wanted - _rms_db(side)) / 20)
    return mid + np.stack([side, -side], axis=1)


def _drums() -> np.ndarray:
    """Steady music with a short, loud hit every half second."""
    x = _mix(-34) * 0.5
    t = np.arange(int(0.05 * SR)) / SR
    hit = 0.7 * np.sin(2 * np.pi * 400 * t) * np.exp(-t / 0.015)
    for start in range(0, x.shape[0] - hit.size, SR // 2):
        x[start: start + hit.size] += hit[:, None]
    return x


def test_width_is_suggested_only_for_narrow_stereo():
    assert WIDTH in _kinds(_stereo(-16))
    assert WIDTH not in _kinds(_stereo(-3))
    assert WIDTH not in _kinds(_mix(-30))                    # mono: nothing to widen
    inverted = _stereo(-16) * np.array([1.0, -1.0])
    assert WIDTH not in _kinds(inverted)


def test_widening_keeps_the_mono_sum_and_the_bass():
    x = _stereo(-16)
    y, largest = widen(x, SR)
    assert 1.0 < largest <= WIDTH_MAX_GAIN_DB
    np.testing.assert_allclose(y.sum(axis=1), x.sum(axis=1), atol=1e-12)
    side_before, side_after = (v[:, :1] - v[:, 1:] for v in (x, y))
    assert 1.0 < _rms_db(side_after) - _rms_db(side_before) < WIDTH_MAX_GAIN_DB + 0.5
    bass = band_signal(y - x, SR, 30, 120)
    assert _rms_db(bass) < _rms_db(band_signal(x, SR, 30, 120)) - 50
    mono = _mix(-30)
    assert widen(mono, SR)[0] is mono


def test_glue_depends_on_the_loudness_target():
    analysis = _analyze(_drums())
    m = analysis.measurements
    needs_none = m.lufs - m.true_peak_db - 1.0               # the peaks land exactly on the ceiling
    assert GLUE not in [s.kind for s in suggest_fixes(analysis, target_lufs=needs_none)]
    assert GLUE in [s.kind for s in suggest_fixes(analysis, target_lufs=needs_none + 6)]


def test_glue_is_bounded_and_keeps_the_stereo_image():
    x = _drums() * np.array([1.0, 0.5])
    y, deepest = glue(x, SR)
    assert 0.5 < deepest <= GLUE_MAX_CUT_DB + 1e-9
    np.testing.assert_allclose(y[:, 1], y[:, 0] * 0.5, atol=1e-12)
    gain = y[:, 0] / np.where(np.abs(x[:, 0]) > 1e-4, x[:, 0], np.nan)
    assert np.nanmax(gain) <= 1 + 1e-9 and np.nanmin(gain) >= 10 ** (-GLUE_MAX_CUT_DB / 20) - 1e-9
    np.testing.assert_allclose(glue(x * 0.1, SR)[0], y * 0.1, atol=1e-9)       # same effect at any level


def test_warmth_is_subtle_and_rounds_the_peaks():
    x = _drums()
    assert WARMTH in _kinds(x)
    assert WARMTH not in _kinds(np.tanh(x * 20) * 0.3)
    y = warm(x, SR)
    assert np.abs(y).max() < np.abs(x).max()
    assert _rms_db(y - x) < _rms_db(x) - 15
    music = _mix(-30)                # the highs must not come out brighter
    before, after = (_rms_db(band_signal(v, SR, 5000, 9000)) - integrated_loudness(v, SR)
                     for v in (music, warm(music, SR)))
    assert abs(after - before) < 0.5


def test_silent_and_very_short_files_get_no_suggestion():
    assert _kinds(np.zeros((SR, 2))) == []
    assert _kinds(np.full((10, 2), 0.1)) == []


def test_fixes_are_opt_in_and_reproducible(tmp_path: Path):
    source = tmp_path / "01 Harsh.wav"
    sf.write(str(source), _mix(-20, 6.0), SR, subtype="PCM_24")

    def master(name: str, fixes: tuple[str, ...]):
        settings = MasteringSettings(output_dir=str(tmp_path / name), style="electronic")
        result, = run_batch([TrackJob(path=str(source), fixes=fixes)], settings)
        assert result.ok, result.error
        assert result.after.true_peak_db <= settings.ceiling_dbtp + 0.05
        return result, hashlib.sha256(Path(result.output_path).read_bytes()).hexdigest()

    plain, plain_hash = master("plain", ())
    first, first_hash = master("a", FIX_ORDER)
    _, second_hash = master("b", FIX_ORDER[::-1])
    assert plain.fixes == () and first.fixes
    assert first_hash == second_hash != plain_hash
    assert all(line in first.description.details for line in first.fixes)
