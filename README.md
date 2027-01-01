# Evenfold

**Master your whole album in one click.** Evenfold makes every song of an album
play at the same loudness, keeps peaks safe from distortion and evens out the
silence between tracks, so the record sounds like one album instead of a pile of
separate exports. No mastering knowledge needed.

![Evenfold in Simple mode](docs/simple-mode.png)

## Download

1. Go to the [**latest release**](../../releases/latest) and download
   `Evenfold-…-windows.zip`.
2. Unzip it anywhere (for example in `Documents`). Keep the whole `Evenfold`
   folder together: `Evenfold.exe` needs the `_internal` folder next to it.
3. Double-click **`Evenfold.exe`**.

Nothing to install, no Python or other software required. Works on Windows 10
and 11 (64-bit).

> **"Windows protected your PC"?** The app isn't code-signed, so Windows
> SmartScreen may warn about it the first time. Click **More info**, then
> **Run anyway**.

## How to use it

1. **Drop your album's WAV files** into the window (or click *Add Files*).
2. Click **Master My Album**.
3. Read what changed for each song, in plain words, then click
   **Open Output Folder**.

The mastered files are saved in a `mastered` folder next to your originals, as
`Song name_mastered.wav`. **Your original files are never modified.**

Not sure yet? Click **Preview Results First**: everything is measured and
processed, but nothing is saved.

## What it does to your songs

| | |
|---|---|
| **Same loudness** | Every track is brought to the same loudness: the loudest level your songs reach without losing their punch, between -14 and -9 LUFS. You can set it yourself, aim for the loudness of a reference track, or keep the natural differences between your songs (a calm intro stays calm). |
| **Safe peaks** | A true-peak limiter stops every peak 1 dB below the digital maximum (-1 dBTP), so nothing distorts, even after MP3/AAC conversion. |
| **Even gaps** | Silence at the start and end of each song is evened out, so the album flows with the same pause between tracks. Songs that run straight into the next one are left as they are. |
| **Original formats** | Each file keeps its own bit depth and sample rate (16/24/32-bit, 44.1 to 192 kHz), even when the album mixes them. |
| **Honest warnings** | Files that are already clipped (distorted) are flagged, with an explanation of what that means. |
| **Suggested fixes** *(you decide)* | Spots highs that are harsh, an unbalanced tone, a messy low end, a narrow stereo image, peaks that are hard to tame or a thin sound, and suggests a gentle correction. Listen to each one with and without the fix, at equal volume, then apply or ignore it. |
| **Adjust by ear** *(after mastering)* | If a song still feels too loud, too dull or too thin next to the others, change its volume, bass or treble, listen, then apply. Only that song is made again, from your original. |
| **Report** | A PDF with the measurements and changes of every song is saved with your mastered files (you can turn this off in the Settings menu). |
| **Tone matching** *(optional)* | Gently nudges the bass/mids/treble of each song toward a reference track you pick: one of the album, or any finished song you like (WAV, FLAC, MP3), which is never changed or saved. |

Everything is explained as you go: hover over any button or setting, or open
**Help › Mastering Basics**.

## Advanced mode

Switch to **Advanced** at the top of the window for the details:

- waveform, tone analyzer and album loudness overview, animated live at your
  screen's refresh rate;
- loudness and true-peak meters, detailed before/after results;
- a player that switches between **Original** and **Mastered** instantly,
  without stopping the music (press **A**), optionally at equal volume;
- editable track titles, artist, album and track numbers, written into the files;
- custom loudness target, peak ceiling, track spacing, one bit depth for every
  file (dithered automatically when reduced), output folder;
- presets to reuse your settings on the next album, and CSV/PDF reports.

![Evenfold in Advanced mode](docs/advanced-mode.png)

## Questions

**Which files can I add?** WAV files: 8, 16, 24 or 32-bit PCM, 32 or 64-bit
float, any sample rate, mono, stereo or surround. Other formats (MP3, FLAC…)
need to be exported to WAV first.

**Why not -14 LUFS, like streaming services?** That's the level they play music
back at, not a goal for mastering: louder songs are simply turned down there.
On Bandcamp, in downloads and on CDs, nothing evens the volume out, so an album
at -14 sounds quiet next to others. Evenfold looks for the loudest level your
songs reach with gentle limiting instead. To choose the level yourself, uncheck
*Auto loudness* in Advanced mode, or load the -14 LUFS preset.

**The original and mastered versions sound the same.** With *Compare at equal
volume* turned on, both play at the same loudness. When mastering mainly changed
the volume of a song, they then sound nearly identical, which is expected; the
app tells you when that's the case. Turn the option off to hear the change.

**How do I uninstall it?** Delete the `Evenfold` folder. The app also keeps its
preferences in the registry (`HKEY_CURRENT_USER\Software\Evenfold`) and your
saved presets in `%APPDATA%\Evenfold` (and a small icon cache in
`%LOCALAPPDATA%\Evenfold`); delete them too for a clean removal.

## For developers

The app is written in Python (PySide6, pyqtgraph, numpy/scipy, pyloudnorm,
pedalboard, soundfile). Windows builds are made by GitHub Actions
(`.github/workflows/release.yml`):

- every push to `main` builds the app and attaches the zip to the run
  (Actions tab › the run › Artifacts);
- pushing a version tag publishes a release with the zip:
  `git tag v1.0.0` then `git push origin v1.0.0`.

Each build runs the audio tests, then checks the compiled app end to end
(analysis, mastering of a test album, reports; playback too, when the machine
has a sound card). It installs the exact library versions listed in
`requirements-lock.txt`, so a new release of a library can't change the app
on its own; `requirements.txt` only sets minimum versions.

To build the executable yourself, with Python 3.14 installed:

```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
powershell -ExecutionPolicy Bypass -File tools\build_exe.ps1
```

The result is `dist\Evenfold\Evenfold.exe`. To build with the same library
versions as the official releases, install `requirements-lock.txt` instead of
`requirements.txt`.

The screenshots in `docs/` are made by
`.venv\Scripts\python -m tools.make_screenshots`.

<details>
<summary>How the mastering chain works</summary>

For every file, in parallel:

1. Read the exact sample format, then the audio as 64-bit float.
2. Measure integrated loudness (ITU-R BS.1770-4), 4x-oversampled true peak and
   existing clipping.
3. Suggested fixes you accepted, each ±3 dB at most: low-end cleanup, a dynamic
   EQ on harsh highs (2-10 kHz, only while they stick out), a tone EQ, stereo
   widening above 300 Hz, gentle "glue" compression and light saturation.
4. Optional tone matching: 5-band comparison with the reference track, gentle
   shelf/peak filters (±3 dB at most).
5. Your bass and treble adjustments, if any, then gain to the loudness target (plus your volume adjustment).
6. Look-ahead true-peak limiter (always after the gain), with a guaranteed
   ceiling; a little make-up gain is added when limiting pulls the loudness
   below the target.
7. Silence normalisation: a 0.1 s lead-in and matching trailing silence.
8. Write a new WAV in the source's own format, atomically, with title, artist,
   album and track number tags.

The same input and settings always give byte-for-byte identical output.

| Folder | Contents |
|---|---|
| `audio/` | analysis, mastering DSP, batch processing, tags, plain-language summaries |
| `ui/` | interface, theme (`theme.py`, `theme.qss`), all help texts (`tooltips.py`), A/B player |
| `reports/` | CSV and PDF reports |
| `tools/` | executable build: PyInstaller recipe, icon, frozen-build check |
| `tests/` | audio and interface tests, test-album generator |

</details>

## License

The Evenfold source code is released under the [MIT license](LICENSE).

The Windows download also bundles open-source libraries under their own
licenses, all listed in **Help › About**. Two of them, pedalboard (GPLv3) and
mutagen (GPLv2+), are copyleft, so the compiled app as a whole is distributed
under the terms of the GPLv3; its complete source code is this repository.
Qt / PySide6 and fpdf2 are LGPLv3; the others are MIT or BSD.
