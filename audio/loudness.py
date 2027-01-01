"""How loud the album should be: the automatic loudness target, and the level
differences between songs for albums that keep them.

There is no single right loudness. Streaming services play everything back at
about the same level, but downloads and sites such as Bandcamp don't, so the
automatic target is the loudest level the songs reach before the limiter has
to do audible work.
"""

from __future__ import annotations

import math
from collections.abc import Iterable

from .analysis import TrackAnalysis

AUTO_TARGET_RANGE = (-14.0, -9.0)     # LUFS: never quieter than streaming playback, never squashed
AUTO_STEP_LU = 0.5                    # rounded down, towards less limiting
AUTO_LIMITING_DB = 1.0                # limiting allowed on the usual peaks of the loud passages
AUTO_MAX_LIMITING_DB = 3.0            # ...and on the single highest peak


def clean_loudness(analysis: TrackAnalysis, ceiling_dbtp: float) -> float | None:
    """The loudest this song gets with gentle limiting, in LUFS. None when it can't be measured."""
    m = analysis.measurements
    if not math.isfinite(m.lufs):
        return None
    usual = ceiling_dbtp - analysis.loud_peak_db + AUTO_LIMITING_DB
    highest = ceiling_dbtp - m.true_peak_db + AUTO_MAX_LIMITING_DB
    return m.lufs + min(usual, highest)


def level_offset(analysis: TrackAnalysis, album: Iterable[TrackAnalysis]) -> float:
    """How far this song sits below the loudest one of the album, in dB (0 or negative)."""
    levels = [a.measurements.lufs for a in album if math.isfinite(a.measurements.lufs)]
    if not levels or not math.isfinite(analysis.measurements.lufs):
        return 0.0
    return min(0.0, analysis.measurements.lufs - max(levels))


def automatic_target(album: Iterable[TrackAnalysis], ceiling_dbtp: float, keep_differences: bool = False) -> float | None:
    """The loudness every song of the album reaches cleanly. None without a measurable song.

    With `keep_differences` it is the level of the loudest song: the quieter ones stay below it.
    """
    album = list(album)
    levels = []
    for analysis in album:
        level = clean_loudness(analysis, ceiling_dbtp)
        if level is not None:
            levels.append(level - (level_offset(analysis, album) if keep_differences else 0.0))
    if not levels:
        return None
    low, high = AUTO_TARGET_RANGE
    return min(high, max(low, math.floor(min(levels) / AUTO_STEP_LU) * AUTO_STEP_LU))
