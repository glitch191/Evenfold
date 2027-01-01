"""End-to-end checks of the explicit constraints in the specification.

    python -m pytest tests -q
"""

from __future__ import annotations

import hashlib
import math
import shutil
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf
from mutagen.wave import WAVE

from audio.analysis import (
    analyze_file,
    detect_clipping,
    integrated_loudness,
    load_audio,
    read_source_format,
    to_db,
    true_peak,
)
from audio.batch import TrackJob, run_batch
from audio.processing import (
    TrackAdjustment,
    MasteringSettings,
    backward_mean,
    needs_dither,
    normalize_silence,
    quantize,
    window_max,
)
from tests.make_test_album import ALBUM, synth, write_album


@pytest.fixture(scope="module")
def album(tmp_path_factory) -> list[Path]:
    return write_album(tmp_path_factory.mktemp("album"))


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _jobs(paths: list[Path]) -> list[TrackJob]:
    return [TrackJob(path=str(p), title=p.stem[3:], artist="Test Artist", track_number=i + 1,
                     track_total=len(paths)) for i, p in enumerate(paths)]


@pytest.fixture(scope="module")
def mastered(album, tmp_path_factory):
    out = tmp_path_factory.mktemp("out")
    hashes = {p: _sha(p) for p in album}
    settings = MasteringSettings(output_dir=str(out), album="Test Album")
    results = run_batch(_jobs(album), settings)
    return results, hashes, out


# --- limiter building blocks -------------------------------------------------

def test_window_helpers_match_brute_force():
    rng = np.random.default_rng(1)
    x = rng.random(200)
    size = 7
    fwd = window_max(x, size, forward=True)
    bwd = window_max(x, size, forward=False)
    mean = backward_mean(x, size)
    for n in range(x.size):
        assert fwd[n] == pytest.approx(x[n:n + size].max())
        assert bwd[n] == pytest.approx(x[max(0, n - size + 1):n + 1].max())
        window = np.concatenate((np.full(max(0, size - 1 - n), x[0]), x[max(0, n - size + 1):n + 1]))
        assert mean[n] == pytest.approx(window.mean())


# --- whole batch ---------------------------------------------------------------

def test_originals_never_modified(mastered):
    _, hashes, _ = mastered
    for path, digest in hashes.items():
        assert _sha(path) == digest


def test_output_keeps_source_format(mastered):
    results, _, _ = mastered
    for r in results:
        assert r.ok, r.error
        src = sf.info(r.path)
        dst = sf.info(r.output_path)
        assert (dst.subtype, dst.samplerate, dst.channels) == (src.subtype, src.samplerate, src.channels)
        assert Path(r.output_path).name.endswith("_mastered.wav")


def test_loudness_and_true_peak_of_written_files(mastered):
    results, _, _ = mastered
    for r in results:
        audio, fmt = load_audio(r.output_path)
        assert to_db(true_peak(audio)) <= -1.0 + 1e-3, r.path
        lufs = integrated_loudness(audio, fmt.samplerate)
        assert abs(lufs - (-14.0)) <= 0.5, (r.path, lufs)


def test_clipping_detected_only_where_expected(mastered):
    results, _, _ = mastered
    flagged = {Path(r.path).name for r in results if r.clipping.clipped}
    assert flagged == {"04 Paper Planes.wav"}
    low_tide = next(r for r in results if r.path.endswith("03 Low Tide.wav"))
    assert low_tide.clipping.over_full_scale > 0


def test_metadata_written(mastered):
    results, _, _ = mastered
    r = results[1]
    tags = WAVE(r.output_path).tags
    assert str(tags["TIT2"].text[0]) == "Neon Drive"
    assert str(tags["TPE1"].text[0]) == "Test Artist"
    assert str(tags["TALB"].text[0]) == "Test Album"
    assert str(tags["TRCK"].text[0]) == "2/6"
    with sf.SoundFile(r.output_path) as f:
        assert f.title == "Neon Drive"


def test_silence_evened_out(mastered):
    results, _, _ = mastered
    for r in results:
        s = r.silence
        name = Path(r.path).name
        if name == "05 Afterglow.wav":          # segue: starts and ends without silence
            assert s.lead_untouched and s.tail_untouched
            continue
        assert s.lead_after_s == pytest.approx(0.1, abs=0.002), name
        assert s.tail_after_s == pytest.approx(1.9, abs=0.002), name


def test_reproducible_and_thread_independent(album, mastered, tmp_path):
    results, _, _ = mastered
    settings = MasteringSettings(output_dir=str(tmp_path), album="Test Album")
    again = run_batch(_jobs(album), settings, workers=1)
    for a, b in zip(results, again):
        assert _sha(Path(a.output_path)) == _sha(Path(b.output_path))


def test_dry_run_writes_nothing(album, tmp_path):
    before = sorted(p.name for p in album[0].parent.iterdir())
    settings = MasteringSettings(output_dir=str(tmp_path / "never"))
    results = run_batch(_jobs(album), settings, dry_run=True)
    assert all(r.ok and r.output_path is None for r in results)
    assert not (tmp_path / "never").exists()
    assert sorted(p.name for p in album[0].parent.iterdir()) == before
    assert not (album[0].parent / "mastered").exists()


def test_forced_bit_depth_dithers_only_reductions(album, tmp_path):
    settings = MasteringSettings(output_dir=str(tmp_path), output_subtype="PCM_16")
    results = run_batch(_jobs(album), settings)
    for r in results:
        assert sf.info(r.output_path).subtype == "PCM_16"
        assert sf.info(r.output_path).samplerate == sf.info(r.path).samplerate
        expected = r.fmt.subtype != "PCM_16"
        assert r.dithered == expected, r.path
    assert not needs_dither("PCM_16", "PCM_24")
    assert needs_dither("FLOAT", "PCM_24")
    assert not needs_dither("PCM_24", "PCM_24")


def test_eq_matching_moves_tone_toward_reference(album, tmp_path):
    reference = next(p for p in album if p.name == "02 Neon Drive.wav")       # bright
    dark = next(p for p in album if p.name == "03 Low Tide.wav")               # dark
    # A low target keeps the limiter out of the way, so only the EQ shapes the tone.
    settings = MasteringSettings(output_dir=str(tmp_path), eq_match=True, target_lufs=-24.0,
                                 eq_reference=str(reference), eq_strength=1.0)
    results = run_batch(_jobs([reference, dark]), settings)
    ref_result, dark_result = results
    assert ref_result.is_eq_reference and not ref_result.eq_bands
    air = {b.label: b.gain_db for b in dark_result.eq_bands}
    assert air.get("Air", 0) > 0.5, dark_result.eq_bands

    ref_bands = analyze_file(reference).spectrum.band_db
    before = analyze_file(dark).spectrum.band_db
    after = analyze_file(dark_result.output_path).spectrum.band_db
    shape = lambda b: b - b.mean()
    assert np.abs(shape(after) - shape(ref_bands)).sum() < np.abs(shape(before) - shape(ref_bands)).sum()


# --- units -------------------------------------------------------------------

@pytest.mark.parametrize("subtype", ["PCM_16", "PCM_24", "PCM_32", "PCM_U8"])
def test_unprocessed_audio_round_trips_bit_exact(tmp_path, subtype):
    rng = np.random.default_rng(3)
    bits = {"PCM_16": 16, "PCM_24": 24, "PCM_32": 32, "PCM_U8": 8}[subtype]
    scale = 2 ** (bits - 1)
    ints = rng.integers(-scale, scale, size=(4000, 2))
    source = tmp_path / "a.wav"
    sf.write(str(source), quantize(ints / scale, subtype), 48000, subtype=subtype)
    audio, _ = load_audio(source)
    np.testing.assert_array_equal(np.rint(audio * scale).astype(np.int64), ints)
    copy = tmp_path / "b.wav"
    sf.write(str(copy), quantize(audio, subtype), 48000, subtype=subtype)
    assert copy.read_bytes() == source.read_bytes()


def test_true_peak_catches_intersample_overs():
    sr = 48000
    n = np.arange(sr)
    # A sine at fs/4 with a 45 degree phase offset: samples peak at 0.707, true peak is 1.0.
    # Faded in and out so the abrupt edges don't ring.
    x = np.sin(2 * np.pi * (sr / 4) * n / sr + np.pi / 4)
    fade = np.hanning(4000)
    x[:2000] *= fade[:2000]
    x[-2000:] *= fade[2000:]
    x = x[:, None]
    assert np.abs(x).max() == pytest.approx(math.sqrt(0.5), abs=1e-6)
    assert true_peak(x) == pytest.approx(1.0, abs=0.01)


def test_silence_normalisation_pads_short_silence():
    sr = 10000
    tone = np.sin(np.arange(sr) / 5.0)[:, None] * 0.5
    audio = np.concatenate((np.zeros((200, 1)), tone, np.zeros((300, 1))))   # 0.02 s lead, 0.03 s tail
    out, report = normalize_silence(audio, sr, lead_in_s=0.1, gap_s=2.0)
    assert report.lead_after_s == pytest.approx(0.1, abs=1e-3)
    assert report.tail_after_s == pytest.approx(1.9, abs=1e-3)
    assert abs(out.shape[0] - (sr + 1000 + 19000)) <= 2    # the tone's own zero crossings at the edges


def test_unsupported_files_are_explained(tmp_path):
    bogus = tmp_path / "not audio.wav"
    bogus.write_bytes(b"hello world" * 100)
    with pytest.raises(Exception) as info:
        read_source_format(bogus)
    assert "WAV" in str(info.value)


def test_album_turned_down_is_explained():
    from audio.summary import batch_summary, turned_down_hint

    def results(*gains):
        return [SimpleNamespace(gain_db=g, input_lufs=-14.0 - g, after=SimpleNamespace(lufs=-14.0), error="",
                                adjustment=TrackAdjustment(), intended_offset_db=0.0, level_offset_db=None)
                for g in gains]

    # Mixes already louder than the target (one only a little): the summary says why it got quieter.
    hint = turned_down_hint(results(-1.3, -2.5, -0.53, -2.7), -14.0)
    assert "turned down" in hint and "Automatic Loudness preset" in hint
    # At a loud target, no suggestion of an even louder preset.
    assert "preset" not in turned_down_hint(results(-1.5, -2.0), -10.0)
    # A track that was raised, or barely changed, means it isn't the whole album.
    assert turned_down_hint(results(-2.0, 1.0), -14.0) == ""
    assert turned_down_hint(results(-2.0, -0.4), -14.0) == ""
    assert turned_down_hint(results(-0.6, -0.7), -14.0) == ""    # less than 1 dB on average
    assert batch_summary(results(-1.0, 3.0), -14.0, dry_run=True).endswith("target.")


def test_reference_can_be_any_audio_file(album, tmp_path):
    from audio.analysis import UnsupportedFileError, reference_profile
    from audio.batch import reference_spectrum

    rng = np.random.default_rng(2)
    song = (rng.standard_normal((44100 * 4, 2)) * 0.1).clip(-1, 1)
    flac = tmp_path / "Reference.flac"
    sf.write(str(flac), song, 44100)
    before = flac.read_bytes()
    job = TrackJob(path=str(album[0]))
    settings = MasteringSettings(output_dir=str(tmp_path / "out"), eq_match=True, eq_reference=str(flac), eq_strength=1.0)
    np.testing.assert_allclose(reference_spectrum([job], settings).band_db, reference_profile(flac).band_db)
    result, = run_batch([job], settings)
    assert result.ok and result.eq_bands and not result.is_eq_reference
    assert flac.read_bytes() == before                      # only read
    assert [f.name for f in (tmp_path / "out").iterdir()] == [Path(result.output_path).name]

    text = tmp_path / "notes.flac"
    text.write_text("not audio")
    silent = tmp_path / "silent.wav"
    sf.write(str(silent), np.zeros((44100, 2)), 44100)
    for bad in (text, silent, tmp_path / "missing.wav"):
        with pytest.raises(UnsupportedFileError):
            reference_profile(bad)


def test_adjustment_changes_one_track_and_matches_its_preview(album, tmp_path):
    from audio.batch import Recipe, render_adjusted
    from audio.processing import dither_seed, needs_dither, quantize

    settings = MasteringSettings(output_dir=str(tmp_path / "out"))
    plain, = run_batch([TrackJob(path=str(album[0]))], settings)
    adjustment = TrackAdjustment(volume_db=-2.0, bass_db=2.0, treble_db=-3.0)
    job = TrackJob(path=str(album[0]), adjustment=adjustment)
    result, = run_batch([job], settings)
    assert result.after.lufs == pytest.approx(plain.after.lufs - 2.0, abs=0.15)
    assert result.after.true_peak_db <= settings.ceiling_dbtp + 0.05
    tilt = (result.spectrum_after.band_db - plain.spectrum_after.band_db)
    assert tilt[0] - tilt[2] > 1.0 and tilt[-1] - tilt[2] < -1.5
    assert "2 dB quieter" in result.description.headline
    assert any("Treble -3.0 dB" in line for line in result.description.details)

    # What is heard before applying is exactly what is saved.
    heard, _silence = render_adjusted(Recipe(TrackJob(path=str(album[0])), settings), adjustment, lambda: False)
    subtype = result.output_subtype
    expected = quantize(heard, subtype, needs_dither(result.fmt.subtype, subtype), dither_seed(heard))
    saved, _ = sf.read(result.output_path, dtype=str(expected.dtype), always_2d=True)
    np.testing.assert_array_equal(saved, expected)


def test_louder_adjustment_keeps_peaks_under_the_ceiling(album, tmp_path):
    settings = MasteringSettings(output_dir=str(tmp_path))
    result, = run_batch([TrackJob(path=str(album[1]), adjustment=TrackAdjustment(volume_db=3.0))], settings)
    assert result.after.true_peak_db <= settings.ceiling_dbtp + 0.05


def test_album_report_is_saved_beside_the_songs(album, tmp_path):
    from audio.summary import batch_summary
    from reports.report_export import ReportEntry, export_csv, report_name, save_album_report

    settings = MasteringSettings(output_dir=str(tmp_path / "out"), album='What: "If"?')
    result, = run_batch([TrackJob(path=str(album[0]), adjustment=TrackAdjustment(volume_db=-1.0))], settings)
    assert batch_summary([result], settings.target_lufs, False).endswith("with your adjustment.")
    entries = [ReportEntry(1, "Song", str(album[0]), result.fmt, result.before, result.clipping, result)]
    for _ in range(2):                                      # the second one replaces the first
        path, = save_album_report([str(tmp_path / "out")], entries, settings, "Done.")
    assert Path(path).read_bytes().startswith(b"%PDF") and Path(path).name == "What_ _If__ - mastering report.pdf"
    assert len(list((tmp_path / "out").glob("*"))) == 2 and not list((tmp_path / "out").glob(".*"))
    assert report_name("") == "Album - mastering report.pdf"
    export_csv(tmp_path / "report.csv", entries, settings)
    assert "Volume -1.0 dB" in (tmp_path / "report.csv").read_text(encoding="utf-8-sig")


def _level(lufs: float, peak: float, loud_peak: float):
    return SimpleNamespace(measurements=SimpleNamespace(lufs=lufs, true_peak_db=peak), loud_peak_db=loud_peak)


def test_automatic_target_is_the_loudest_clean_level():
    from audio.loudness import automatic_target

    punchy, dense = _level(-12.3, 0.2, -1.7), _level(-10.4, -0.1, -0.2)
    assert automatic_target([punchy], -1.0) == -11.0          # -10.6, rounded towards less limiting
    assert automatic_target([punchy, dense], -1.0) == -11.0   # the most demanding song decides
    assert automatic_target([punchy], -2.0) == -12.0
    assert automatic_target([_level(-20.0, 0.0, -1.0)], -1.0) == -14.0
    assert automatic_target([_level(-5.0, 0.0, -0.1)], -1.0) == -9.0
    stray_hit = _level(-15.0, 0.0, -8.0)
    assert automatic_target([stray_hit], -1.0) == -13.0       # its single highest peak counts too
    silent = _level(float("-inf"), -120.0, -120.0)
    assert automatic_target([silent], -1.0) is None and automatic_target([], -1.0) is None
    assert automatic_target([punchy, silent], -1.0) == -11.0
    # A calm song with high peaks no longer limits the others when it stays below them.
    calm = _level(-20.0, -3.0, -4.0)
    assert automatic_target([punchy, calm], -1.0) == -14.0
    assert automatic_target([punchy, calm], -1.0, keep_differences=True) == -11.0


def test_level_differences_are_kept(tmp_path):
    from audio.loudness import level_offset
    from audio.summary import batch_summary

    sr = 44100
    loud = synth(ALBUM[0], 5)[: sr * 8]
    paths = []
    for name, gain_db in (("loud", 0.0), ("calm", -6.0)):
        paths.append(str(tmp_path / f"{name}.wav"))
        sf.write(paths[-1], loud * 10 ** (gain_db / 20), sr, subtype="FLOAT")
    settings = MasteringSettings(target_lufs=-16.0, keep_differences=True, output_dir=str(tmp_path / "out"))
    jobs = [TrackJob(path=p, analysis=analyze_file(p)) for p in paths]
    for job in jobs:
        job.level_offset_db = level_offset(job.analysis, [j.analysis for j in jobs])
    first, second = run_batch(jobs, settings, dry_run=False)
    assert abs(first.after.lufs + 16.0) < 0.3 and abs(second.after.lufs + 22.0) < 0.3
    assert abs(first.gain_db - second.gain_db) < 0.1
    assert any("below the loudest" in line for line in second.description.details)
    assert batch_summary([first, second], -16.0, False) == "2 tracks mastered, all within 0.1 LU of the target."
