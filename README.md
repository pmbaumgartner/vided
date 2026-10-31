# Vided

Vided is a small local command-line tool for making screen recordings shorter
and safer to share.

It trims dead air, speeds up longer pauses, and lets you blur fixed rectangular
areas like emails, account IDs, tokens, URL bars, sidebars, or terminal panes. It
runs locally with `ffmpeg`; your video does not leave your machine.

Vided is intended to be used as a CLI tool with `uvx` or `uv tool`, not as a
Python library dependency.

## Example

This is the 90-second public-domain NASA fixture in this repo. VAD trim keeps
speech at normal speed and removes or speeds up the gaps, producing a
61.1-second output.

**Input, 90.0s**

https://github.com/user-attachments/assets/24b476e4-72d3-4bad-843a-3c801cc3adcb

**VAD trim, 61.1s**

https://github.com/user-attachments/assets/c0ccba07-e2be-45b0-a6a9-d4a7d57f3f28

```bash
uvx vided init tests/fixtures/media/realistic-speech-gaps.mp4 --output-dir realistic-speech-gaps-vad --symlink --overwrite
uvx vided trim realistic-speech-gaps-vad --detector vad --overwrite
uvx vided render realistic-speech-gaps-vad --overwrite
```

The final clip is written to `realistic-speech-gaps-vad/output/final.mp4`.

## Install

Requirements: `uv`, `ffmpeg`, and `ffprobe`. `uv` provides Python 3.11+ if needed.

```bash
uvx vided --help          # one-off use (uvx is short for `uv tool run`)
uv tool install vided     # or install a persistent `vided` command
uvx vided doctor          # check ffmpeg/ffprobe when something fails
```

Optional: install the packaged skill so a coding agent can drive Vided for you:

```bash
uvx vided install-skill --agent claude   # or --agent codex
```

## Workflow

Every project is a folder. Commands take that folder, and existing outputs are
replaced only with `--overwrite`.

### 1. Create a project

```bash
uvx vided init /path/to/recording.mp4 --output-dir my-video
```

This copies the recording into `my-video/input/original.mp4` (`--symlink` links it
instead). Without `--output-dir`, the folder is named after the input file.

### 2. Trim

```bash
uvx vided trim my-video --detector vad --overwrite
```

Trim writes `work/trimmed.mp4`, which later steps use, so run it even if you only
want to blur (use `--mode keep`).

Choose a detector:

- `--detector vad`: speech-aware. Best for narration, interviews, demos, lectures.
- `--detector audio` (default): keeps any sufficiently loud sound, such as music,
  game audio, or sound effects.

Choose what happens to the gaps with `--mode`:

| Mode | Gaps |
| --- | --- |
| `hybrid` (default) | gaps under 1.5s are cut; longer gaps play at 8x, muted |
| `cut` | all gaps are cut |
| `speed` | all gaps play at 8x, muted |
| `keep` | nothing is trimmed |

Tuning:

- `--silent-speed 4` changes the 8x speed; `--no-mute-silent-audio` keeps gap audio.
- `--speed-indicator` shows a ▶▶ 8x badge on sped-up gaps lasting at least 1
  output second (`--speed-indicator-corner`, `--speed-indicator-style`,
  `--speed-indicator-min-seconds`).
- Audio detector: `--margin 0.2s` pads around sound (`BEFORE,AFTER` also works);
  `--smooth 0.2s,0.1s` bridges silences shorter than the first value and ignores
  sounds shorter than the second.
- VAD: `--vad-threshold`, `--vad-merge-gap-seconds` (seconds), and
  `--vad-min-speech-ms`, `--vad-min-silence-ms`, `--vad-speech-pad-ms` (milliseconds).

Trim options apply to that run only. When you re-trim, repeat them, or set them in
`project.json` under `trim` (for example `"detector": "vad"`) to make them the
project default.

### 3. Blur sensitive areas (optional)

```bash
uvx vided ui my-video
```

This opens a local browser UI (Ctrl+C stops it). In the UI:

1. Click a thumbnail where the redaction starts.
2. Click **Set start**.
3. Draw the rectangle to blur.
4. Click a thumbnail where it ends.
5. Click **Add redaction**.

Select a saved redaction to move or resize it or change its pre/post buffers
(0.5s by default). Changes save automatically to `redactions.json`.

Check placement without rendering the whole video:

```bash
uvx vided contact-sheet my-video --overwrite
```

This writes `output/contact-sheet-preview.jpg`, a grid of frames with each
redaction outlined.

### 4. Render

```bash
uvx vided render my-video --overwrite
```

This writes `output/final.mp4` with redactions and overlays applied. If there is
nothing to apply, it copies `work/trimmed.mp4`.

Common options:

- `--compress smart`: smaller screen recordings. Keeps native resolution for
  readable text, caps the frame rate at 30fps (`--max-fps 24` to go lower), keeps
  H.264, and test-encodes short samples to pick settings. Fails rather than
  producing a file larger than its source unless you pass `--allow-larger`.
- `--compression-priority size`: with smart compression, allows H.265 for smaller
  files that some players cannot open.
- `--audio-preset level` or `voice-safe`: see [Audio presets](#audio-presets).
- `--output output/custom.mp4`: write somewhere other than `output/final.mp4`.
- `--render-source original`: render from the original recording instead of
  `work/trimmed.mp4`. Useful when you trimmed with `--compress smart` for a small
  review copy. It draws the speed indicator only when `trim.speed_indicator.enabled`
  is set in `project.json`.
- `--sample-duration 10`: render a short sample (`output/final-sample-*.mp4`, or
  `--sample-output PATH`) without touching the final video. Also works on `trim`.
- `--dry-run`: print the ffmpeg command without writing files.

Review the final video as a contact sheet (`output/contact-sheet.jpg`):

```bash
uvx vided contact-sheet my-video --source final --overwrite
```

Shortcuts: `trim --compress smart` makes a smaller `work/trimmed.mp4`, and
`trim --final` also copies it to `output/final.mp4` (`--final-output PATH` for
another path) when you don't need redactions or overlays.

### Re-trimming

Redactions are stored in source-video time, so they follow the same moments
after a re-trim. If a re-trim restores footage that was previously cut, Vided
prints a reminder to review it in `vided ui`: that footage may need new
redactions.

Transcripts, sections, and overlays use output time. After a re-trim, transcript
Markdown is refreshed automatically, but `sections.json` and `overlays.json` must
be reviewed and their `trim_timeline` updated (see below).

## Transcripts, Chapters, and Titles (optional)

### Transcribe

```bash
uvx --from 'vided[transcribe]' vided transcribe my-video
```

This writes `work/transcript.md` (output times, for reading) and
`work/transcript.json` (source times). The first run downloads
[NVIDIA parakeet-tdt-0.6b-v3](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3)
(CC BY 4.0, 25 European languages); later runs work offline. Audio stays local and
no LLM is called. Times are approximate (±0.2s). Use `--profile low-memory` on
machines with little RAM and `--overwrite` to transcribe again.

### Sections

Sections are the video's outline. They drive MP4 chapters, per-section files, and
on-screen topic banners. Create `my-video/sections.json` from the transcript:

```json
{
  "schema_version": 1,
  "timeline": "output",
  "trim_timeline": "0123456789ab",
  "sections": [
    {"title": "Introduction", "start": 0},
    {"title": "Demo", "start": 125.4}
  ]
}
```

Copy `trim_timeline` from the `Trim timeline:` line in `work/transcript.md`; if
it doesn't match the current trim, `vided sections` reports the expected value. The
first section starts at `0`, starts increase, and each section ends where the
next begins. Starts are output seconds or `HH:MM:SS.sss`.

```bash
uvx vided sections my-video                   # validate and print a table
uvx vided sections my-video --format youtube  # YouTube chapter list
uvx vided render my-video --chapters --overwrite        # embed MP4 chapters
uvx vided render my-video --section-titles --overwrite  # show titles on screen
uvx vided split my-video                      # one file per section
```

`split` re-encodes `output/final.mp4` (or `--final-video PATH`) into
`output/sections/01-introduction.mp4`, `02-demo.mp4`, and so on. Run `render`
first. Existing section files require `--overwrite`; files left over from an
earlier split are removed, and other files in the folder are kept.

### Titles and text overlays

Overlays add other on-screen text: an opening title, names, terms, or shortcuts.
Use `--section-titles` for topics rather than repeating them as overlays. Create
`my-video/overlays.json` with the same envelope as `sections.json`:

```json
{
  "schema_version": 1,
  "timeline": "output",
  "trim_timeline": "0123456789ab",
  "overlays": [
    {"type": "title", "text": "Exploring the Universe", "subtitle": "NASA · 1976", "start": 0, "duration": 3, "background": "dim"},
    {"type": "lower-third", "text": "Light-years", "start": 12, "position": "bottom-left"}
  ]
}
```

| Field | Values |
| --- | --- |
| `type` | `title` or `lower-third` (required) |
| `text`, `start` | required; `start` in output seconds or `HH:MM:SS.sss` |
| `subtitle` | optional text |
| `duration` | default 3s for titles, 4s for lower-thirds |
| `theme` | `dark` (default) or `light` |
| `background` | titles only: `solid` (default) or `dim` |
| `position` | lower-thirds only: `bottom-left` (default) or any other corner |

Overlays cover the video; they do not add time. `render` applies `overlays.json`
automatically when it exists. Check them first:

```bash
uvx vided overlays my-video                    # validate and print a table
uvx vided overlays my-video --preview --overwrite
uvx vided overlays my-video --section-titles --preview --overwrite
```

`--preview` writes one still per overlay to `output/overlay-previews/`. Add
`--section-titles` to include section banners exactly as `render --section-titles`
will show them; an opening title at `0` replaces the first banner.

## Audio Presets

Audio is copied unchanged unless you choose a preset:

```text
none        copy audio unchanged
level       normalize speech to a conservative -18 LUFS target
voice-safe  gentle voice cleanup plus the same conservative loudness target
```

Preview a preset on up to 15 seconds of the longest normal-speed stretch of
`work/trimmed.mp4`, or choose the snippet with `--start` and `--duration`:

```bash
uvx vided audio-preview my-video --audio-preset voice-safe --overwrite
uvx vided audio-preview my-video --audio-preset level --start 60 --duration 15 --overwrite
uvx vided render my-video --audio-preset voice-safe --overwrite
```

## Project Files

```text
my-video/
  project.json             # probed video info, settings, and the current trim
  redactions.json          # blur rectangles, in source time and pixels
  sections.json            # optional outline, in output time
  overlays.json            # optional titles and lower-thirds, in output time
  input/original.mp4
  work/trimmed.mp4
  work/transcript.md       # optional, output time
  work/transcript.json     # optional, source time
  output/final.mp4
  output/contact-sheet-preview.jpg
  output/contact-sheet.jpg
  output/sections/         # from `vided split`
```

`project.json` holds the defaults that `trim`, `render`, and `ui` use when no
option overrides them. Some settings have no flag: `trim.audio_threshold`
(`0.04`, `"4%"`, or `"-28dB"`), `trim.long_silence_min_seconds` (`1.5`), and
`trim.vad.manual_keep_ranges` (source ranges such as `{"start": 10, "end": 20}`
that VAD always keeps). Every command validates the whole file; unknown fields
are errors.

Each redaction in `redactions.json` has a unique `id`, `source_start` and
`source_end` in source seconds, and a `rect` (`x`, `y`, `w`, `h`) in source
pixels. Optional `style` is `{"type": "blur"}` (default) or
`{"type": "solid", "color": "black"}`, and optional `buffer_pre_seconds` and
`buffer_post_seconds` override `defaults`.

Trim, render, and split validate each new file before replacing the previous
one, so a failed run keeps the last good output.

## Commands

```text
init            create a one-video project
trim            remove or speed up silence
transcribe      optionally transcribe audio locally
sections        validate sections and print them as text or YouTube chapters
overlays        validate overlays and optionally write preview stills
ui              open the local redaction UI
contact-sheet   render a preview or final contact sheet
render          render the final video
split           split the final video into one file per section
audio-presets   list audio presets
audio-preview   render a short audio preset preview
doctor          check ffmpeg/ffprobe and optional onnx_asr availability
install-skill   install the packaged coding-agent skill
```

Run `uvx vided <command> --help` for every option.

## Limitations

- Rectangles are fixed. There is no object tracking.
- After a re-trim restores footage, review it: source-time redactions cannot
  cover content that was never reviewed.
- Thumbnails and contact sheets show the first frame at or after each timestamp.
  They are for review, not frame-accurate edits.
- Rotation metadata and unusual pixel aspect ratios are not normalized.
- The UI server binds to `127.0.0.1` by default. Do not expose it publicly.

## More Examples

These use `tests/fixtures/media/realistic-speech-gaps.mp4`. Regenerate them with
`scripts/generate_example_media.sh` (`--upload` to replace the
[release assets](https://github.com/pmbaumgartner/vided/releases/tag/examples)).

**Audio detector trim, 83.1s**

https://github.com/user-attachments/assets/b3fa0e0c-a767-4ca6-a7eb-49278230bea1

**Audio preset preview: level, 12.5s**

https://github.com/user-attachments/assets/965bb188-f499-4c42-924c-1755b85d1a81

**Audio preset preview: voice-safe, 12.5s**

https://github.com/user-attachments/assets/388c075f-d94b-4cf2-bab8-cff070fc38b1

## Development

From a repo checkout, use `uv run` for contributor workflows:

```bash
uv sync
uv run vided doctor
```

Run tests:

```bash
uv run pytest
```

Format, lint, and type-check:

```bash
uv run ruff format src tests
uv run ruff check src tests
uv run ty check src tests
```

Install and run pre-commit hooks:

```bash
uv run prek install
uv run prek run --stage pre-commit
```

Run fixture e2e tests:

```bash
uv run pytest --run-e2e -m e2e
```

Install the Playwright browser before browser e2e tests:

```bash
uv run playwright install chromium
uv run pytest --run-e2e -m browser --browser chromium
```

The repo includes two Git LFS-tracked public-domain NASA fixtures:

- `tests/fixtures/media/realistic-speech-gaps.mp4`
- `tests/fixtures/media/realistic-speech-gaps-short.mp4`

Source and license notes live beside each fixture as `*.LICENSE.md`.

## Release Notes

Every commit with package source or release metadata changes must bump the
package version with zerover. Tests, workflows, docs, scripts, dev dependencies,
and `uv.lock`-only changes do not require a bump.

```bash
uv version --bump patch
git add pyproject.toml uv.lock
```

After committing, add the matching tag:

```bash
version="$(uv version --short)"
git tag -a "v$version" -m "v$version"
git push origin HEAD --tags
```

Publishing runs from `.github/workflows/publish.yml` when a `v*` tag is pushed.
