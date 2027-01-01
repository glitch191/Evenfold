"""The album being mastered: tracks, settings, selection and background work.

Views never talk to each other. They observe the Session's signals and call
its methods. Analysis of newly added files and the mastering batch both run on
thread pools, so the window stays responsive.
"""

from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass, field, replace
from pathlib import Path

from PySide6.QtCore import QObject, QThreadPool, Signal

from audio.analysis import (
    SourceFormat,
    SpectrumProfile,
    TrackAnalysis,
    UnsupportedFileError,
    analyze_file,
    read_source_format,
    read_reference,
)
from audio.batch import (
    MEMORY_BUDGET,
    BatchRunner,
    MemoryBudget,
    Recipe,
    TrackJob,
    TrackResult,
    default_workers,
    output_folders,
    plan_outputs,
)
from audio.fixes import TONE, Suggestion, album_outlier_warning, mix_warnings, suggest_fixes
from audio.loudness import AUTO_TARGET_RANGE, automatic_target, level_offset
from audio.metadata import TrackMetadata, guess_from_filename, read_metadata
from audio.processing import DEFAULT_TARGET_LUFS, TARGET_LUFS_RANGE, MasteringSettings, TrackAdjustment
from audio.summary import adjustment_summary, batch_summary

from .settings import AppSettings

STATUS_LABELS = {
    "analyzing": "Analyzing",
    "waiting": "Waiting",
    "processing": "Processing",
    "done": "Done",
    "previewed": "Previewed",
    "failed": "Needs attention",
}

# Settings that change the exported files (audio, tags or location). Editing any of
# them after mastering makes the existing results outdated.
_OUTPUT_FIELDS = ("target_lufs", "keep_differences", "ceiling_dbtp", "eq_match", "eq_reference", "eq_strength",
                  "even_spacing", "gap_s", "output_subtype", "output_dir", "album", "album_artist")
FIX_CHOICES = ("accepted", "ignored")


def _natural_key(path: str) -> list:
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", Path(path).name)]


def _norm(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


@dataclass(eq=False)
class Track:
    uid: int
    path: str
    title: str
    track_number: int
    artist: str = ""
    fmt: SourceFormat | None = None
    analysis: TrackAnalysis | None = None
    result: TrackResult | None = None
    status: str = "analyzing"
    progress: float = 0.0
    stage: str = ""
    error: str = ""
    fix_choices: dict[str, str] = field(default_factory=dict)    # fix kind -> one of FIX_CHOICES
    adjustment: TrackAdjustment = TrackAdjustment()              # made by ear, may not be saved yet
    recipe: Recipe | None = None                                 # what made the mastered file

    @property
    def filename(self) -> str:
        return Path(self.path).name

    @property
    def status_label(self) -> str:
        return STATUS_LABELS[self.status]

    @property
    def usable(self) -> bool:
        return self.analysis is not None


@dataclass(frozen=True)
class ReferenceFile:
    """A song outside the album that only serves as the tone reference."""

    path: str
    spectrum: SpectrumProfile
    lufs: float

    @property
    def title(self) -> str:
        return Path(self.path).stem


class _AnalysisRelay(QObject):
    finished = Signal(int, object, str, object)   # uid, TrackAnalysis | None, error, TrackMetadata | None
    referenceRead = Signal(str, object, str)      # path, (SpectrumProfile, LUFS) | None, error


class Session(QObject):
    tracksChanged = Signal()                # added, removed or reordered
    trackChanged = Signal(int)              # uid: status, progress, analysis, result or metadata
    selectionChanged = Signal(int)          # uid, or -1 when nothing is selected
    settingsChanged = Signal()
    adjustmentChanged = Signal(int)         # uid: moved by the user, not saved yet
    aboutToStart = Signal(bool)             # dry run; emitted before any file is touched
    busyChanged = Signal(bool)              # a batch started or stopped
    batchProgress = Signal(float, str)      # overall fraction, stage text
    batchFinished = Signal(bool, bool, str)  # dry run, cancelled, plain-language summary
    notice = Signal(str, str)               # level ("info" | "warn"), plain-language message

    def __init__(self, app_settings: AppSettings, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.app_settings = app_settings
        self.settings = self._default_settings()
        self.tracks: list[Track] = []
        self.selected_uid = -1
        self.reference_file: ReferenceFile | None = None
        self.reference_loading = ""             # path of the reference file being read
        self.results_stale = False
        self.last_run_dry: bool | None = None
        self.last_run_ok = True
        self.last_summary = ""
        self.batch_settings: MasteringSettings | None = None   # what the latest results were made with
        self.output_dirs: list[str] = []
        self._next_uid = 1
        self._batch_uids: list[int] = []
        self._batch_recipes: list[Recipe] = []
        self._adjusting = False                 # the batch only applies adjustments
        self._batch_snapshot: tuple = ()
        self._stale_before_batch = False

        self._analysis_pool = QThreadPool(self)
        self._analysis_pool.setMaxThreadCount(default_workers())
        self._relay = _AnalysisRelay(self)
        self._relay.finished.connect(self._on_analyzed)
        self._relay.referenceRead.connect(self._on_reference_read)

        self.runner = BatchRunner(self)
        self.runner.trackProgress.connect(self._on_track_progress)
        self.runner.trackFinished.connect(self._on_track_finished)
        self.runner.progress.connect(self._on_batch_progress)
        self.runner.finished.connect(self._on_batch_finished)
        self._stage = ""

    def _default_settings(self) -> MasteringSettings:
        target = self.app_settings.default_target_lufs
        return MasteringSettings(target_lufs=DEFAULT_TARGET_LUFS if target is None else target,
                                 auto_target=target is None, output_subtype=self.app_settings.output_subtype_override)

    # ------------------------------------------------------------------ loudness target
    def _analyses(self) -> list[TrackAnalysis]:
        return [t.analysis for t in self.tracks if t.analysis is not None]

    def clean_target(self) -> float | None:
        """The loudness the album reaches without audible limiting."""
        return automatic_target(self._analyses(), self.settings.ceiling_dbtp, self.settings.keep_differences)

    def _follow_album(self) -> bool:
        """Bring the automatic target up to date. Returns True when it changed."""
        target = self.clean_target() if self.settings.auto_target and not self.analyzing else None
        if target is None or target == self.settings.target_lufs:
            return False
        self.settings.target_lufs = target
        if self.has_results:
            self.results_stale = True
        return True

    def level_offset(self, track: Track) -> float | None:
        """How far below the loudest song this one stays, or None when the levels are evened out."""
        if not self.settings.keep_differences or track.analysis is None:
            return None
        return level_offset(track.analysis, self._analyses())

    def track_target(self, track: Track) -> float:
        """The loudness this track is meant to have, without the changes made by ear."""
        made = track.result is not None and track.result.ok
        offset = track.result.level_offset_db if made else self.level_offset(track)
        return round(self.settings.target_lufs + (offset or 0.0), 1)

    def reference_lufs(self) -> float | None:
        """Loudness of the chosen reference, None without a measurable one."""
        if self.reference_spectrum() is None:
            return None
        track = self.reference_track()
        value = track.analysis.measurements.lufs if track is not None else self.reference_file.lufs
        return value if math.isfinite(value) else None

    def reference_target(self) -> float | None:
        """The target that comes closest to the reference without squashing the songs."""
        value = self.reference_lufs()
        return None if value is None else round(min(AUTO_TARGET_RANGE[1], max(TARGET_LUFS_RANGE[0], value)), 1)

    # ------------------------------------------------------------------ queries
    def track(self, uid: int) -> Track | None:
        return next((t for t in self.tracks if t.uid == uid), None)

    def selected(self) -> Track | None:
        return self.track(self.selected_uid)

    def index_of(self, uid: int) -> int:
        return next((i for i, t in enumerate(self.tracks) if t.uid == uid), -1)

    @property
    def busy(self) -> bool:
        return self.runner.running

    @property
    def analyzing(self) -> bool:
        return any(t.status == "analyzing" for t in self.tracks)

    @property
    def can_master(self) -> bool:
        return bool(self.tracks) and not self.busy and not self.analyzing and any(t.usable for t in self.tracks)

    @property
    def has_results(self) -> bool:
        return any(t.result is not None and t.result.ok for t in self.tracks)

    def reference_track(self) -> Track | None:
        if not self.settings.eq_reference:
            return None
        key = _norm(self.settings.eq_reference)
        return next((t for t in self.tracks if _norm(t.path) == key), None)

    def reference_spectrum(self) -> SpectrumProfile | None:
        """What the tone is matched to, from the album or from another file. None when matching is off."""
        if not self.settings.eq_match or not self.settings.eq_reference:
            return None
        track = self.reference_track()
        if track is not None:
            return track.analysis.spectrum if track.analysis else None
        other = self.reference_file
        return other.spectrum if other is not None and other.path == self.settings.eq_reference else None

    # ------------------------------------------------------------------ tracks
    def add_paths(self, paths: list[str]) -> int:
        """Add WAV files (folders are searched one level deep). Returns how many were added."""
        if self.busy:
            self.notice.emit("warn", "Wait for mastering to finish before adding more tracks.")
            return 0
        found: list[str] = []
        for raw in paths:
            p = Path(raw)
            if p.is_dir():
                found.extend(str(f) for f in p.iterdir() if f.is_file() and f.suffix.lower() == ".wav")
            elif p.is_file() and p.suffix.lower() == ".wav":
                found.append(str(p))
        skipped_other = sum(1 for raw in paths if Path(raw).is_file() and Path(raw).suffix.lower() != ".wav")
        if not self.tracks:
            self._reset_run_state()

        existing = {_norm(t.path) for t in self.tracks}
        new_paths = []
        for path in sorted(found, key=_natural_key):
            if _norm(path) not in existing:
                existing.add(_norm(path))
                new_paths.append(path)

        used_numbers = {t.track_number for t in self.tracks}
        next_number = max(used_numbers, default=0) + 1
        for path in new_paths:
            number, title = guess_from_filename(path)
            if number is None or number in used_numbers:
                number = next_number
            used_numbers.add(number)
            next_number = max(used_numbers) + 1
            track = Track(uid=self._next_uid, path=path, title=title, track_number=number)
            self._next_uid += 1
            self.tracks.append(track)
            self._start_analysis(track)

        if skipped_other:
            noun = "file was" if skipped_other == 1 else "files were"
            self.notice.emit("warn", f"{skipped_other} {noun} skipped because only WAV files can be mastered.")
        if new_paths:
            self._sort()
            self.tracksChanged.emit()
            if self.selected() is None:
                self.select(self.tracks[0].uid)
        return len(new_paths)

    def remove(self, uid: int) -> None:
        if self.busy:
            return
        index = self.index_of(uid)
        if index < 0:
            return
        track = self.tracks.pop(index)
        if self.settings.eq_reference and _norm(self.settings.eq_reference) == _norm(track.path):
            self._drop_reference()
        retargeted = self._follow_album()
        self.tracksChanged.emit()
        if retargeted:
            self.settingsChanged.emit()
        if uid == self.selected_uid:
            neighbour = self.tracks[min(index, len(self.tracks) - 1)].uid if self.tracks else -1
            self.select(neighbour)

    def _drop_reference(self) -> None:
        if self.settings.eq_reference is None and not self.settings.eq_match:
            return
        if self.settings.eq_match and self.has_results:
            self.results_stale = True
        self.settings.eq_reference, self.settings.eq_match = None, False
        self.settingsChanged.emit()

    def use_reference_file(self, path: str) -> None:
        """Match the tone to a song that isn't part of the album. It is read in the background."""
        in_album = next((t for t in self.tracks if _norm(t.path) == _norm(path)), None)
        if in_album is not None:
            self.reference_loading = ""
            self.update_settings(eq_match=True, eq_reference=in_album.path)
            return
        self.reference_loading = path
        self.settingsChanged.emit()
        relay = self._relay

        def task() -> None:
            found, error = None, ""
            try:
                found = read_reference(path)
            except UnsupportedFileError as exc:
                error = str(exc)
            except MemoryError:
                error = "There wasn't enough memory to read this file."
            except Exception as exc:
                error = f"This file couldn't be read. ({exc})"
            relay.referenceRead.emit(path, found, error)

        self._analysis_pool.start(task)

    def _on_reference_read(self, path: str, found: tuple[SpectrumProfile, float] | None, error: str) -> None:
        if path != self.reference_loading:
            return                          # another reference was chosen meanwhile
        self.reference_loading = ""
        if found is None:
            self.notice.emit("warn", f"“{Path(path).name}” can't be used as a reference. {error}")
            self.settingsChanged.emit()
            return
        self.reference_file = ReferenceFile(path, *found)
        if self.settings.eq_match and self.settings.eq_reference == path:
            self.settingsChanged.emit()
        else:
            self.update_settings(eq_match=True, eq_reference=path)

    def _reset_run_state(self) -> None:
        """Forget the outcome of the previous run (a new album is starting)."""
        self.output_dirs = []
        self.results_stale = False
        self.last_run_dry = None
        self.last_run_ok = True
        self.last_summary = ""
        self.batch_settings = None

    def clear(self) -> None:
        if self.busy:
            return
        self.tracks.clear()
        self._reset_run_state()
        if self.reference_file is None or self.settings.eq_reference != self.reference_file.path:
            self._drop_reference()          # a reference from outside the album stays for the next one
        self.tracksChanged.emit()
        self.select(-1)

    def select(self, uid: int) -> None:
        if uid != self.selected_uid:
            self.selected_uid = uid if self.track(uid) else -1
            self.selectionChanged.emit(self.selected_uid)

    def set_track_meta(self, uid: int, *, title: str | None = None, artist: str | None = None,
                       number: int | None = None) -> None:
        track = self.track(uid)
        if track is None:
            return
        before = (track.title, track.artist, track.track_number)
        if title is not None:
            track.title = title.strip()
        if artist is not None:
            track.artist = artist.strip()
        if number is not None and number != track.track_number:
            track.track_number = max(1, number)
            self._sort()
            self.tracksChanged.emit()
        if (track.title, track.artist, track.track_number) != before and self.has_results:
            self.results_stale = True       # the tags in the exported files are now out of date
        self.trackChanged.emit(uid)

    def _sort(self) -> None:
        self.tracks.sort(key=lambda t: t.track_number)

    # ------------------------------------------------------------------ settings
    def update_settings(self, **changes) -> None:
        if "target_lufs" in changes:
            changes.setdefault("auto_target", False)        # a target chosen by hand stays put
        changed = {k for k, v in changes.items() if getattr(self.settings, k) != v}
        if not changed:
            return
        for key in changed:
            setattr(self.settings, key, changes[key])
        if self.settings.eq_match and not self.settings.eq_reference and self.tracks:
            self.settings.eq_reference = (self.selected() or self.tracks[0]).path
        if changed & set(_OUTPUT_FIELDS) and self.has_results:
            self.results_stale = True
        self._follow_album()
        self.settingsChanged.emit()

    def set_save_report(self, on: bool) -> None:
        if on != self.app_settings.save_report:
            self.app_settings.save_report = on
            self.settingsChanged.emit()

    def apply_preset(self, values: dict) -> None:
        before = [getattr(self.settings, name) for name in _OUTPUT_FIELDS]
        self.settings.apply_preset(values)
        if self.settings.eq_match and not self.settings.eq_reference and self.tracks:
            self.settings.eq_reference = (self.selected() or self.tracks[0]).path
        self._follow_album()
        if [getattr(self.settings, name) for name in _OUTPUT_FIELDS] != before and self.has_results:
            self.results_stale = True
        self.settingsChanged.emit()

    def reset_settings(self) -> None:
        defaults = self._default_settings()
        if defaults.auto_target:
            defaults.target_lufs = self.settings.target_lufs        # found again from the album
        self.update_settings(**{k: getattr(defaults, k) for k in (
            "target_lufs", "auto_target", "keep_differences", "ceiling_dbtp", "eq_match", "eq_strength", "even_spacing", "gap_s", "output_subtype")})

    # ------------------------------------------------------------------ suggested fixes
    def suggestions(self, track: Track) -> list[Suggestion]:
        if track.analysis is None:
            return []
        found = suggest_fixes(track.analysis, self.settings.target_lufs + (self.level_offset(track) or 0.0), self.settings.ceiling_dbtp)
        if self.reference_spectrum() is not None and self.reference_track() is not track:
            found = [s for s in found if s.kind != TONE]     # tone matching already takes care of it
        return found

    def accepted_fixes(self, track: Track) -> tuple[str, ...]:
        return tuple(s.kind for s in self.suggestions(track) if track.fix_choices.get(s.kind) == "accepted")

    def pending_suggestions(self) -> int:
        """Suggestions of the whole album that were neither accepted nor ignored."""
        return sum(1 for t in self.tracks for s in self.suggestions(t) if s.kind not in t.fix_choices)

    def mix_warnings(self, track: Track) -> list[str]:
        if track.analysis is None:
            return []
        warnings = mix_warnings(track.analysis)
        outlier = album_outlier_warning(track.analysis, [t.analysis for t in self.tracks if t.analysis is not None])
        return warnings + ([outlier] if outlier else [])

    def choose_fix(self, uid: int, kind: str, choice: str | None) -> None:
        """Accept or ignore a suggestion (None goes back to undecided)."""
        track = self.track(uid)
        if track is None or self.busy or track.fix_choices.get(kind) == choice:
            return
        before = self.accepted_fixes(track)
        if choice in FIX_CHOICES:
            track.fix_choices[kind] = choice
        else:
            track.fix_choices.pop(kind, None)
        if self.accepted_fixes(track) != before and self.has_results:
            self.results_stale = True
        self.trackChanged.emit(uid)

    # ------------------------------------------------------------------ analysis
    def _start_analysis(self, track: Track) -> None:
        relay, uid, path = self._relay, track.uid, track.path

        def task() -> None:
            analysis, error, meta = None, "", None
            try:
                fmt = read_source_format(path)
                budget = MemoryBudget.estimate(fmt) // 2
                MEMORY_BUDGET.acquire(budget)
                try:
                    analysis = analyze_file(path)
                finally:
                    MEMORY_BUDGET.release(budget)
                meta = read_metadata(path)
            except UnsupportedFileError as exc:
                error = str(exc)
            except MemoryError:
                error = "There wasn't enough memory to analyze this file. Close other apps and add it again."
            except Exception as exc:
                error = f"This file couldn't be read. ({exc})"
            relay.finished.emit(uid, analysis, error, meta)

        self._analysis_pool.start(task)

    def _on_analyzed(self, uid: int, analysis: TrackAnalysis | None, error: str, meta: TrackMetadata | None) -> None:
        track = self.track(uid)
        if track is None:
            return
        if analysis is None:
            track.status, track.error = "failed", error
        else:
            track.analysis, track.fmt, track.status = analysis, analysis.fmt, "waiting"
            if meta is not None:
                if meta.title:
                    track.title = meta.title
                if meta.artist:
                    track.artist = meta.artist
                if meta.album and not self.settings.album:
                    self.settings.album = meta.album
                    self.settingsChanged.emit()
        retargeted = self._follow_album()
        self.trackChanged.emit(uid)
        if retargeted:
            self.settingsChanged.emit()
        if not self.analyzing:
            self.busyChanged.emit(self.busy)

    # ------------------------------------------------------------------ batch
    @property
    def writing(self) -> bool:
        """A real (not preview) batch is running, so output files may be replaced at any moment."""
        return self.busy and not self.runner.dry_run

    def _snapshot(self) -> tuple:
        """Everything that shapes the exported files, to tell whether results are still current."""
        settings = tuple(getattr(self.settings, name) for name in _OUTPUT_FIELDS)
        tracks = tuple((t.uid, t.title, t.artist, t.track_number, self.accepted_fixes(t)) for t in self.tracks)
        return settings, tracks

    def start(self, dry_run: bool) -> bool:
        if not self.can_master:
            return False
        self.aboutToStart.emit(dry_run)     # lets the player release files that are about to be replaced
        usable = [t for t in self.tracks if t.usable]
        total = len(usable)
        jobs = [TrackJob(path=t.path, title=t.title, artist=t.artist, track_number=t.track_number, track_total=total,
                         analysis=t.analysis, fixes=self.accepted_fixes(t), adjustment=t.adjustment,
                         level_offset_db=self.level_offset(t)) for t in usable]
        settings = self.settings.copy()
        reference = self.reference_spectrum()
        settings.eq_match = reference is not None
        if not dry_run:
            plan_outputs(jobs, settings)
        self.batch_settings = settings
        self._adjusting = False
        self._launch(usable, [Recipe(job, settings, reference) for job in jobs], dry_run)
        return True

    def _launch(self, tracks: list[Track], recipes: list[Recipe], dry_run: bool) -> None:
        self._batch_uids = [t.uid for t in tracks]
        self._batch_recipes = recipes
        self._batch_snapshot = self._snapshot()
        self._stale_before_batch = self.results_stale
        for t in tracks:
            t.status, t.progress, t.stage = "processing", 0.0, "Waiting to start"
        self._stage = "Starting"
        # Start first, so `busy` is already true for everything that reacts to the updates below.
        self.runner.start(recipes, dry_run)
        self.busyChanged.emit(True)
        for t in tracks:
            self.trackChanged.emit(t.uid)

    # ------------------------------------------------------------------ adjustments after mastering
    def can_adjust(self, track: Track | None) -> bool:
        """True when the track has a mastered file that can be made again with an adjustment."""
        if track is None or track.recipe is None or track.result is None or not track.result.output_path:
            return False
        # Never write over a file of the album, should a mastered file have been added to it.
        return _norm(track.recipe.job.output_path) not in {_norm(t.path) for t in self.tracks}

    def set_adjustment(self, uid: int, **changes: float) -> None:
        track = self.track(uid)
        if track is None or self.busy:
            return
        adjustment = replace(track.adjustment, **changes)
        if adjustment != track.adjustment:
            track.adjustment = adjustment
            self.adjustmentChanged.emit(uid)

    def unsaved_adjustments(self) -> list[Track]:
        return [t for t in self.tracks if self.can_adjust(t) and t.adjustment != t.result.adjustment]

    def apply_adjustments(self) -> bool:
        """Make the adjusted tracks again from their originals. The rest of the album isn't touched."""
        tracks = self.unsaved_adjustments()
        if not tracks or self.busy or self.analyzing:
            return False
        self.aboutToStart.emit(False)
        self._adjusting = True
        self._launch(tracks, [replace(t.recipe, job=replace(t.recipe.job, adjustment=t.adjustment, title=t.title,
                                                            artist=t.artist, track_number=t.track_number))
                              for t in tracks], dry_run=False)
        return True

    def cancel(self) -> None:
        self.runner.cancel()

    def _on_track_progress(self, index: int, fraction: float, text: str) -> None:
        track = self.track(self._batch_uids[index])
        if track is not None:
            track.progress, track.stage = fraction, text
            self._stage = f"{track.title}: {text}"
            self.trackChanged.emit(track.uid)

    def _on_track_finished(self, index: int, result: TrackResult | None) -> None:
        track = self.track(self._batch_uids[index])
        if track is None:
            return
        track.progress, track.stage = 1.0, ""
        if result is None or (self._adjusting and result.error):    # stopped, or its previous file is still there
            previous = track.result
            if previous is None:
                track.status = "waiting"
            elif previous.error:
                track.status = "failed"
            else:
                track.status = "previewed" if previous.dry_run else "done"
        else:
            track.result = result
            track.status = "failed" if result.error else ("previewed" if result.dry_run else "done")
            track.error = result.error
            if result.output_path:
                track.recipe = self._batch_recipes[index]
        self.trackChanged.emit(track.uid)

    def _on_batch_progress(self, fraction: float) -> None:
        self.batchProgress.emit(fraction, self._stage)

    def _on_batch_finished(self, dry_run: bool, cancelled: bool) -> None:
        if self._adjusting:
            self._on_adjustments_finished(cancelled)
            return
        results = [r for r in self.runner.results if r is not None]
        self.last_run_dry = dry_run
        changed_meanwhile = self._snapshot() != self._batch_snapshot
        self.results_stale = changed_meanwhile or (cancelled and self._stale_before_batch)
        if not dry_run:
            saved = output_folders([x.job for x, r in zip(self._batch_recipes, self.runner.results) if r is not None and r.ok])
            self.output_dirs = list(dict.fromkeys(saved + (self.output_dirs if cancelled else [])))
        if cancelled:
            summary = "Stopped. Tracks that were already finished are kept."
        else:
            summary = batch_summary(results, self.batch_settings.target_lufs, dry_run)
        self.last_summary = summary
        self.last_run_ok = not cancelled and all(r.ok for r in results)
        self.busyChanged.emit(False)
        self.batchFinished.emit(dry_run, cancelled, summary)

    def _on_adjustments_finished(self, cancelled: bool) -> None:
        """The album's own run state is left as it was: only some of its files were made again."""
        failed = [(t.title, r.error) for t, r in zip(map(self.track, self._batch_uids), self.runner.results)
                  if t is not None and r is not None and r.error]
        changed = sum(1 for r in self.runner.results if r is not None and r.ok)
        summary = adjustment_summary(changed, failed)
        if cancelled:
            summary = f"Stopped. {summary}".strip()
        self.last_run_dry, self.last_run_ok, self.last_summary = False, not (cancelled or failed), summary
        self.busyChanged.emit(False)
        self.batchFinished.emit(False, cancelled, summary)
