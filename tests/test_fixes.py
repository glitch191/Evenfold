"""Checks of the suggested fixes: detection, processing and opt-in behaviour.

    python -m pytest tests/test_fixes.py -q
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from audio.analysis import SourceFormat, analyze_audio, band_signal, spectrum_profile
from audio.batch import TrackJob, run_batch
from audio.fixes import (
    HARSH_MAX_CUT_DB,
    HARSHNESS,
    LOW_END,
    TONE,
    TONE_MAX_GAIN_DB,
    apply_fixes,
    clean_low_end,
    mix_warnings,
    soften_harshness,
    suggest_fixes,
    tone_bands,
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
    y, _ = apply_fixes(x, samplerate, (LOW_END, HARSHNESS, TONE))
    assert y.shape == x.shape and np.isfinite(y).all()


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
    first, first_hash = master("a", (HARSHNESS, TONE))
    _, second_hash = master("b", (TONE, HARSHNESS))
    assert plain.fixes == () and first.fixes
    assert first_hash == second_hash != plain_hash
    assert all(line in first.description.details for line in first.fixes)
