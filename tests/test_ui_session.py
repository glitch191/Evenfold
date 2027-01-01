"""Regression tests for the window's state handling (runs headless).

    python -m pytest tests/test_ui_session.py -q
"""

from __future__ import annotations

import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_LOGGING_RULES", "qt.multimedia.ffmpeg*=false")

from PySide6.QtCore import QSettings  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from tests.make_test_album import ALBUM, synth  # noqa: E402
from ui import theme  # noqa: E402


def _pump(app, seconds: float) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.005)


def _wait(app, condition, timeout: float = 120.0) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        app.processEvents()
        if condition():
            return
        time.sleep(0.005)
    raise TimeoutError


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    import soundfile as sf

    from audio.processing import quantize
    from ui import theme
    from ui.main_window import MainWindow
    from ui.settings import AppSettings
    from ui.visualizers import configure_pyqtgraph

    app = QApplication.instance() or QApplication([])
    theme.apply(app)
    configure_pyqtgraph()
    root = tmp_path_factory.mktemp("ui")
    album = root / "album"
    album.mkdir()
    for i in (0, 3):
        spec = ALBUM[i]
        sf.write(str(album / spec.name), quantize(synth(spec, 1000 + i), spec.subtype), spec.samplerate,
                 subtype=spec.subtype)
    settings = AppSettings(QSettings(str(root / "settings.ini"), QSettings.Format.IniFormat))
    settings.onboarding_done = True
    window = MainWindow(settings)
    window.show()
    session = window.session
    session.add_paths([str(album)])
    _wait(app, lambda: not session.analyzing)
    session.update_settings(output_dir=str(root / "out"))
    yield app, window, root
    session.results_stale = False
    window.close()


def test_remaster_while_mastered_version_is_loaded(env):
    app, window, _ = env
    s, engine = window.session, window.engine
    s.start(dry_run=False)
    _wait(app, lambda: not s.busy)
    track = s.tracks[0]
    s.select(track.uid)
    _wait(app, lambda: engine.has_mastered())
    engine.set_version("mastered")
    assert engine.version == "mastered"

    s.update_settings(even_spacing=False)
    s.start(dry_run=False)
    _wait(app, lambda: not s.busy)
    assert all(t.status == "done" for t in s.tracks), [t.error for t in s.tracks]
    # The player follows the new result: no silence edit any more, so no timeline offset.
    assert track.result.silence is None
    _wait(app, lambda: engine.has_mastered())
    assert engine._offset_s == 0.0 and engine._source.offset == 0
    assert not s.results_stale


def test_settings_menus_are_locked_during_a_batch(env):
    app, window, _ = env
    s = window.session
    s.start(dry_run=True)
    assert s.busy
    assert not window.act_depths["PCM_16"].isEnabled()
    assert not window.act_load_preset.isEnabled()
    _wait(app, lambda: not s.busy)
    assert window.act_depths["PCM_16"].isEnabled()


def test_metadata_edit_marks_results_stale(env):
    app, window, _ = env
    s = window.session
    s.results_stale = False
    s.set_track_meta(s.tracks[0].uid, title="New Title")
    assert s.results_stale
    s.start(dry_run=False)
    _wait(app, lambda: not s.busy)
    assert not s.results_stale


def test_seek_before_play_is_kept(env):
    app, window, _ = env
    s, engine = window.session, window.engine
    s.select(s.tracks[1].uid)
    _wait(app, lambda: engine.ready)
    engine.set_version("original")
    engine.seek(3.0)
    _pump(app, 0.3)
    engine.toggle()
    _pump(app, 0.6)
    position = engine.position()
    engine.toggle()
    assert position > 2.5


def test_ab_switch_keeps_playing_without_a_jump(env):
    app, window, _ = env
    s, engine = window.session, window.engine
    s.select(s.tracks[0].uid)
    _wait(app, lambda: engine.ready and engine.has_mastered())
    engine.set_version("original")
    engine.seek(1.0)
    engine.play()
    _pump(app, 0.5)
    before, restarts = engine.position(), engine._start_frame
    engine.set_version("mastered")
    _pump(app, 0.5)
    after = engine.position()
    playing = engine.playing
    engine.pause()
    assert playing
    assert engine._start_frame == restarts          # the stream never restarted
    assert 0.35 < after - before < 0.75            # time kept flowing through the switch
    assert engine._source.mix == 1.0               # the crossfade finished on the mastered version


def test_equal_volume_is_off_at_first_and_explains_identical_versions(env):
    app, window, _ = env
    s, engine, card = window.session, window.engine, window.advanced.player
    assert not engine.level_match and not card.match.isChecked()
    gain_only = next(t for t in s.tracks if t.result.limiter.max_reduction_db < 0.05)   # Paper Planes
    limited = next(t for t in s.tracks if t.result.limiter.max_reduction_db > 1.0)      # Opening
    for track, expected in ((gain_only, "level_match_identical"), (limited, "level_match_subtle")):
        s.select(track.uid)
        _wait(app, lambda: engine.ready and engine.has_mastered())
        assert card.hint.isHidden()                  # nothing to explain while volumes differ
        card.match.setChecked(True)
        from ui.tooltips import TIPS
        assert not card.hint.isHidden() and card.hint.text() == TIPS[expected][1], engine.matched_difference_db
        card.match.setChecked(False)


def test_playback_stops_at_the_end(env):
    app, window, _ = env
    engine = window.engine
    _wait(app, lambda: engine.ready)
    engine.seek(engine.duration() - 0.3)
    engine.play()
    _wait(app, lambda: not engine.playing, timeout=5)
    assert engine.position() == 0.0


def test_click_on_progress_bar_jumps_there(env):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest

    app, window, _ = env
    window.set_mode("advanced")
    _pump(app, 0.3)
    slider = window.advanced.player.position
    engine = window.engine
    _wait(app, lambda: engine.ready)
    QTest.mouseClick(slider, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                     QPoint(int(slider.width() * 0.75), slider.height() // 2))
    _pump(app, 0.1)
    assert abs(engine.position() / engine.duration() - 0.75) < 0.05
    window.set_mode("simple")


def test_mix_source_crossfades_on_one_shared_timeline():
    import numpy as np

    from ui.playback import FRAME_BYTES, _MixSource

    src = _MixSource()
    src.original = np.full((1000, 2), 0.5, np.float32)
    src.mastered = np.full((800, 2), -0.25, np.float32)
    src.offset = 200                                  # mastered frame 0 plays at original frame 200
    src.end, src.volume, src.fade_step = 1000, 1.0, 1 / 50
    first = src.render(300)
    assert np.allclose(first, 0.5)
    src.target = 1.0
    fade = src.render(100)[:, 0]
    assert src.index == 400 and src.mix == 1.0
    assert fade[0] > 0.4 and np.allclose(fade[60:], -0.25)
    assert np.all(np.abs(np.diff(fade)) < 0.05)      # smooth: no click
    rest = np.frombuffer(src.readData(10_000), np.float32).reshape(-1, 2)
    assert rest.shape[0] == 600 and np.allclose(rest, -0.25)
    assert src.readData(FRAME_BYTES * 10) == b""


def test_clear_forgets_previous_outcome(env):
    app, window, root = env
    s = window.session
    assert s.last_summary
    window.engine.release_files()
    s.clear()
    assert s.last_summary == "" and s.output_dirs == [] and s.last_run_dry is None
    s.add_paths([str(root / "album")])
    _wait(app, lambda: not s.analyzing)
    assert window.simple.master.outcome_box.isHidden()


def test_built_in_presets_are_complete_and_explained(env):
    from audio.summary import LOUDER_PRESET_LUFS
    from ui.presets import BUILT_IN
    from ui.tooltips import PRESET_TIPS

    _app, window, _root = env
    assert set(PRESET_TIPS) == set(BUILT_IN)
    assert all("even_spacing" in values for values in BUILT_IN.values())
    assert any(values.get("target_lufs") == LOUDER_PRESET_LUFS for values in BUILT_IN.values())
    session = window.session
    before = session.settings.copy()
    try:
        session.apply_preset(BUILT_IN["Continuous Mix (-14 LUFS, no gaps)"])
        assert not session.settings.even_spacing
        session.apply_preset(BUILT_IN["Rock, Pop & Electronic (-11 LUFS)"])
        assert session.settings.even_spacing and session.settings.target_lufs == -11.0
    finally:
        session.apply_preset(before.preset_dict())
        session.results_stale = False


def test_mouse_wheel_scrolls_the_side_column_without_changing_settings(env):
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent

    app, window, _root = env
    window.set_mode("advanced", save=False)
    settings, side = window.advanced.settings_card, window.advanced.side
    window.resize(1640, 720)
    settings.setMinimumHeight(700)    # taller than either column, so both have to scroll
    controls = (settings.target, settings.ceiling, settings.gap, settings.depth, window.advanced.suggestions.reference)
    for width, column in ((theme.SIDE_PANEL_WIDTH, 0), (theme.TWO_COLUMNS_WIDTH, 1)):       # folded, then side by side
        window.advanced.main_split.setSizes([360, 1608 - 360 - width, width])
        _pump(app, 0.3)
        bar = side.scrolls[column].verticalScrollBar()
        if column:
            controls = controls[:4]
        assert bar.maximum() > 0
        bar.setValue(0)
        before = [c.value() if hasattr(c, "value") else c.currentIndex() for c in controls]
        start = bar.value()
        for control in controls:
            centre = QPointF(control.rect().center())
            event = QWheelEvent(centre, QPointF(control.mapToGlobal(centre.toPoint())), QPoint(0, 0), QPoint(0, -120),
                                Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
            app.sendEvent(control, event)
        after = [c.value() if hasattr(c, "value") else c.currentIndex() for c in controls]
        assert after == before
        assert bar.value() > start              # the wheel scrolled the column instead
    settings.setMinimumHeight(0)
    window.set_mode("simple", save=False)


def test_controls_use_two_columns_when_there_is_room(env):
    app, window, _root = env
    for mode, view in (("simple", window.simple), ("advanced", window.advanced)):
        window.set_mode(mode, save=False)
        window.resize(1920, 1010)
        if mode == "advanced":
            view.main_split.setSizes([424, 760, theme.TWO_COLUMNS_WIDTH])
        _pump(app, 0.3)
        first, second = view.side.scrolls
        assert not second.isHidden() and all(second.isAncestorOf(w) for w in view.side._second)
        assert view.master.isVisible() and view.suggestions.isVisible()
        assert view.side._second[0].y() == 0                # starts at the top of its column
    window.set_mode("simple", save=False)
    window.resize(1280, 720)
    _pump(app, 0.3)
    first, second = window.simple.side.scrolls
    assert second.isHidden() and all(first.isAncestorOf(w) for w in window.simple.side._second)


def test_suggested_fix_is_opt_in_and_can_be_auditioned(env):
    from audio.fixes import HARSHNESS, LOW_END, Suggestion

    app, window, _root = env
    s, engine = window.session, window.engine
    track = s.tracks[0]
    s.select(track.uid)
    found = [Suggestion(LOW_END, "Low", "p", "a", 1.0), Suggestion(HARSHNESS, "High", "p", "a", 1.0)]
    s.suggestions = lambda t: found if t is track else []       # independent of the synthetic mix
    try:
        s.trackChanged.emit(track.uid)
        s.start(dry_run=False)
        _wait(app, lambda: not s.busy)
        assert track.result.fixes == ()                         # undecided: nothing is applied
        assert s.pending_suggestions() == 2
        _wait(app, lambda: engine.ready and engine.has_mastered())

        engine.set_version("original")
        mastered, offset = engine._source.mastered, engine._offset_s
        card = window.simple.suggestions
        assert [b.suggestion.kind for b in card.boxes] == [LOW_END, HARSHNESS]
        card.boxes[0].listen.click()
        _wait(app, lambda: engine.audition_ready)
        assert engine.version == "mastered" and engine._source.mastered is not mastered
        assert not card.boxes[0].compare.isHidden() and card.boxes[1].compare.isHidden()
        card.boxes[0].listen.click()
        assert engine.audition is None and not engine.playing
        assert engine._source.mastered is mastered and engine._offset_s == offset and engine.version == "original"

        card.boxes[0].listen.click()                            # selecting another track ends the audition
        _wait(app, lambda: engine.audition_ready)
        s.select(s.tracks[1].uid)
        assert engine.audition is None and engine.version == "original"
        s.select(track.uid)

        s.choose_fix(track.uid, LOW_END, "accepted")
        s.choose_fix(track.uid, HARSHNESS, "ignored")
        assert s.results_stale and s.pending_suggestions() == 0
        s.start(dry_run=True)
        _wait(app, lambda: not s.busy)
        assert len(track.result.fixes) == 1 and "Low end" in track.result.fixes[0]
        assert not s.results_stale
        s.choose_fix(track.uid, LOW_END, None)
        assert s.results_stale
    finally:
        del s.suggestions
        track.fix_choices.clear()
        s.trackChanged.emit(track.uid)


def test_reference_from_outside_the_album(env):
    import numpy as np
    import soundfile as sf

    app, window, root = env
    s = window.session
    pickers = (window.simple.suggestions.reference, window.advanced.suggestions.reference)
    song = root / "Favourite Song.flac"
    sf.write(str(song), np.random.default_rng(2).standard_normal((44100 * 3, 2)) * 0.1, 44100)
    notices = []
    s.notice.connect(lambda _level, text: notices.append(text))
    count = len(s.tracks)
    try:
        s.use_reference_file(str(song))
        assert all("Reading" in p.currentText() for p in pickers)
        _wait(app, lambda: not s.reference_loading)
        assert s.settings.eq_match and s.reference_spectrum() is s.reference_file.spectrum
        assert all(p.currentText() == "Favourite Song" for p in pickers)
        assert len(s.tracks) == count                       # it isn't mastered with the album
        assert not any(x.kind == "tone" for t in s.tracks for x in s.suggestions(t))
        s.start(dry_run=True)
        _wait(app, lambda: not s.busy)
        assert s.batch_settings.eq_match and s.batch_settings.eq_reference == str(song)
        assert any("Favourite Song" in line for t in s.tracks for line in t.result.description.details)

        (root / "broken.mp3").write_text("not audio")       # a bad file keeps the current reference
        s.use_reference_file(str(root / "broken.mp3"))
        _wait(app, lambda: not s.reference_loading)
        assert "broken.mp3" in notices[-1] and pickers[0].currentText() == "Favourite Song"

        s.use_reference_file(s.tracks[1].path)              # a track of the album is used as such
        assert s.reference_track() is s.tracks[1] and not s.reference_loading
        s.update_settings(eq_match=False)
        assert s.reference_spectrum() is None and all(p.currentText() == "None" for p in pickers)
    finally:
        s.reference_file = None
        s.update_settings(eq_match=False, eq_reference=None)


def test_one_suggestion_is_open_at_a_time(env):
    from audio.fixes import GLUE, LOW_END, WARMTH, Suggestion

    app, window, _root = env
    s, view = window.session, window.simple
    track = s.tracks[0]
    s.select(track.uid)
    found = [Suggestion(kind, kind, "p", "a", 1.0) for kind in (LOW_END, GLUE, WARMTH)]
    s.suggestions = lambda t: found if t is track else []
    card = view.suggestions

    def opened():
        return [b.suggestion.kind for b in card.boxes if not b.details.isHidden()]

    try:
        s.trackChanged.emit(track.uid)
        assert opened() == [LOW_END]                        # the first one to decide
        card.boxes[2].title.click()
        assert opened() == [WARMTH]
        card.boxes[2].title.click()
        assert opened() == []
        s.choose_fix(track.uid, GLUE, "ignored")
        card.boxes[0]._choose("accepted")
        assert opened() == [WARMTH]                         # moves on to the next undecided one
    finally:
        del s.suggestions
        track.fix_choices.clear()
        s.trackChanged.emit(track.uid)


def test_waveform_image_matches_the_envelope_and_is_fast(env):
    import numpy as np

    from ui.visualizers import _EnvelopeItem

    n, width, height = 20000, 1600, 400
    item = _EnvelopeItem("after")
    level = np.full(n, 0.5, np.float32)
    level[n // 2:] = 0.25
    item.set_data(np.arange(n) / 100, level, -level, level / 2)
    render = (width, height, width / 200, -height / 2, 0.0, height / 2)
    started = time.perf_counter()
    image = item._render(*render)
    assert time.perf_counter() - started < 0.2              # drawing a path took about 0.5 s
    alpha = [image.pixelColor(400, y).alphaF() for y in (90, 110, 199, 290, 310)]
    assert alpha == pytest.approx([0, 0.45, 1 - 0.55 * 0.05, 0.45, 0], abs=0.01)
    assert image.pixelColor(1200, 140).alphaF() == 0 and image.pixelColor(1200, 160).alphaF() == pytest.approx(0.45, abs=0.01)
    zoomed = item._render(width, height, width * 5, -height / 2, -100 * width * 5.0, height / 2)     # few bins on screen
    assert zoomed.pixelColor(800, 160).alphaF() == pytest.approx(0.45, abs=0.02)


def test_adjusting_a_mastered_track(env):
    from pathlib import Path

    from audio.processing import TrackAdjustment

    app, window, root = env
    s, engine = window.session, window.engine
    first, other = s.tracks[0], s.tracks[1]
    s.select(first.uid)
    report = root / "out" / "Album - mastering report.pdf"
    report.unlink(missing_ok=True)
    originals = [Path(t.path).read_bytes() for t in s.tracks]
    s.start(dry_run=True)                                   # a preview saves nothing, so there is nothing to adjust
    _wait(app, lambda: not s.busy)
    card = window.simple.adjust
    assert not report.exists() and card.controls.isHidden() and not card.hint.isHidden()

    s.start(dry_run=False)
    _wait(app, lambda: not s.busy)
    _wait(app, lambda: engine.ready and engine.has_mastered())
    assert report.read_bytes().startswith(b"%PDF")
    assert not card.controls.isHidden() and not card.apply.isEnabled()
    loudness, untouched = first.result.after.lufs, Path(other.result.output_path).read_bytes()
    other_result, stale = other.result, s.results_stale
    try:
        original, mastered = engine._source.original, engine._source.mastered
        card.sliders["volume_db"].setValue(-4)
        assert first.adjustment == TrackAdjustment(volume_db=-2.0) and card.apply.isEnabled()
        assert window.advanced.adjust.sliders["volume_db"].value() == -4        # both modes show the same
        card.listen.click()
        _wait(app, lambda: engine.audition_ready)
        src = engine._source
        assert src.original is mastered and src.mastered is not mastered        # current against adjusted
        assert (src.gain_original, src.gain_mastered) == (1.0, 1.0)             # at their real volume
        rendered = src.mastered
        card.sliders["volume_db"].setValue(-6)
        assert src.gain_mastered == pytest.approx(10 ** (-1 / 20))              # heard at once...
        _wait(app, lambda: src.mastered is not rendered)
        assert src.gain_mastered == 1.0                                         # ...then rendered exactly
        card.listen.click()
        assert src.original is original and src.mastered is mastered and engine.audition is None

        before = report.read_bytes()
        card.apply.click()
        _wait(app, lambda: not s.busy)
        assert first.result.after.lufs == pytest.approx(loudness - 3.0, abs=0.15)
        assert other.result is other_result and Path(other.result.output_path).read_bytes() == untouched
        assert [Path(t.path).read_bytes() for t in s.tracks] == originals
        assert report.read_bytes() != before and s.results_stale == stale
        assert s.last_summary.startswith("1 track adjusted") and not card.apply.isEnabled()

        # A file that can't be replaced keeps its previous version, and the adjustment can be tried again.
        good, output = first.result, Path(first.result.output_path)
        card.sliders["volume_db"].setValue(0)
        _wait(app, lambda: engine.ready and engine.has_mastered())
        first.recipe.job.output_path = str(root / "settings.ini" / "x.wav")     # its folder is a file
        s.apply_adjustments()
        _wait(app, lambda: not s.busy)
        assert first.result is good and first.status == "done" and not s.last_run_ok and output.exists()
        assert "keeps its previous version" in s.last_summary and card.apply.isEnabled()

        window.act_save_report.trigger()                    # turned off from the menu
        assert not s.app_settings.save_report and not window.advanced.settings_card.report.isChecked()
        report.unlink()
        s.start(dry_run=False)
        _wait(app, lambda: not s.busy)
        assert not report.exists() and first.result.after.lufs == pytest.approx(loudness, abs=0.1)
    finally:
        s.set_save_report(True)
        first.adjustment = TrackAdjustment()


def test_target_follows_the_album_unless_set_by_hand(env):
    from audio.loudness import automatic_target
    from ui.presets import BUILT_IN

    _app, window, _root = env
    s, card = window.session, window.advanced.settings_card
    before = s.settings.copy()
    try:
        s.update_settings(auto_target=True, keep_differences=False)
        found = automatic_target([t.analysis for t in s.tracks], s.settings.ceiling_dbtp)
        assert s.settings.target_lufs == found == card.target.value() and not card.target.isEnabled()
        s.update_settings(target_lufs=-12.5)
        assert not s.settings.auto_target and card.target.isEnabled() and not card.auto.isChecked()
        s.apply_preset(BUILT_IN["Automatic Loudness (recommended)"])
        assert s.settings.target_lufs == found
        s.apply_preset({"target_lufs": -16.0})          # a preset saved by an earlier version
        assert not s.settings.auto_target and s.settings.target_lufs == -16.0

        s.update_settings(keep_differences=True)
        targets = [s.track_target(t) for t in s.tracks if t.result is None or t.result.level_offset_db is not None]
        offsets = [s.level_offset(t) for t in s.tracks]
        assert max(offsets) == 0.0 > min(offsets) and all(t <= -16.0 for t in targets)

        reference = min(s.tracks, key=lambda t: abs(t.analysis.measurements.lufs + 14.0))
        s.update_settings(eq_match=True, eq_reference=reference.path)
        suggestions = window.simple.suggestions if hasattr(window.simple, "suggestions") else window.advanced.suggestions
        suggestions._on_aim()
        assert s.settings.target_lufs == s.reference_target() and not s.settings.auto_target
        suggestions._on_aim()
        assert s.settings.auto_target
    finally:
        s.apply_preset(before.preset_dict())
        s.results_stale = False


def test_default_target_is_automatic_until_one_is_chosen(tmp_path):
    from ui.settings import AppSettings

    settings = AppSettings(QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat))
    assert settings.default_target_lufs is None
    settings.default_target_lufs = -12.0
    assert settings.default_target_lufs == -12.0
    settings.default_target_lufs = None
    assert settings.default_target_lufs is None
