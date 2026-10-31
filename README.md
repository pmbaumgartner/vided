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

That output has no blur redactions, so it can be generated with the automatic
trim workflow:

```bash
uvx vided init tests/fixtures/media/realistic-speech-gaps.mp4 --output-dir realistic-speech-gaps-vad --symlink --overwrite
uvx vided trim realistic-speech-gaps-vad --detector vad --overwrite
uvx vided render realistic-speech-gaps-vad --overwrite
```

The final clip is written to `realistic-speech-gaps-vad/output/final.mp4`.

## Run as a Tool

Requirements:

- `uv`
- `ffmpeg`
- `ffprobe`
- Python 3.11 or newer, provided by `uv` or your system

Run Vided with `uvx` for one-off CLI use. `uvx` is the short form of
`uv tool run`:

```bash
uvx vided --help
```

For frequent use, install the command persistently:

```bash
uv tool install vided
vided --help
```

The examples below use `uvx vided ...` so they work without a project-local
install.

## Workflow

Optional: install the packaged coding-agent skill:

```bash
uvx vided install-skill --agent codex
uvx vided install-skill --agent claude
```

Create a project:

```bash
uvx vided init /path/to/recording.mp4 --output-dir my-video
```

Trim silence:

```bash
uvx vided trim my-video --detector vad --overwrite
```

Use VAD for speech-heavy videos like narration, interviews, demos, and lectures.
Use the default audio-level detector when non-speech audio matters, such as
music, game audio, room sound, or sound effects.

For redaction, open the local browser UI:

```bash
uvx vided ui my-video
```

In the UI:

1. Click a thumbnail where the redaction starts.
2. Click **Set start**.
3. Draw the rectangle to blur.
4. Click a thumbnail where it ends.
5. Click **Add redaction**.

`redactions.json.defaults` supplies redaction defaults. Effective coverage is the
source interval projected through the current trim, plus pre/post buffers in output
seconds, clipped to the output duration. Select a saved redaction to edit its
buffers. The UI and renderer share this resolution.

Render a contact sheet preview to review redaction placement without rendering
the full final video. Preview sheets sample the trimmed video and show each
redaction as a translucent outlined blur region:

```bash
uvx vided contact-sheet my-video --overwrite
```

Render the final blurred video. By default, Vided copies when no video work is
needed; otherwise it renders from `work/trimmed.mp4`:

```bash
uvx vided render my-video --overwrite
```

For smaller screen recordings, make smart compression part of the final render:

```bash
uvx vided render my-video --compress smart --overwrite
```

Optional: render a contact sheet from the final video:

```bash
uvx vided contact-sheet my-video --source final --overwrite
```

## Common Tasks

Trim with the default audio-level detector:

```bash
uvx vided trim my-video --overwrite
```

Malformed saved trim-timeline metadata is rejected before encoding or replacing existing output.

This keeps any sufficiently loud audio activity, including non-speech sound.
Audio smoothing (`--smooth silence,speech`, default `0.2s,0.1s`) first removes
speech runs shorter than the speech threshold, then fills silence runs shorter
than the silence threshold in the result. These two passes include boundary
runs; runs exactly at a threshold stay unchanged. Gap filling has the final say.

Trim with speech-aware VAD:

```bash
uvx vided trim my-video --detector vad --overwrite
```

This is best when the important content is mostly spoken words.

Preview an audio preset on the longest detected speech/sound segment:

```bash
uvx vided audio-preview my-video --audio-preset voice-safe --overwrite
```

Render with an audio preset:

```bash
uvx vided render my-video --audio-preset voice-safe --overwrite
```

Render a smaller screen-recording output with smart compression:

```bash
uvx vided render my-video --compress smart --overwrite
```

Smart-compression estimates sample the retained, fully filtered output, including
trim/speed decisions, overlays, redactions, and audio processing. Temporary estimate
samples do not publish media or update project metadata.

Smart compression preserves native resolution for readable UI text, caps high
frame-rate recordings to 30fps by default, keeps H.264 for compatibility, and
uses source-aware audio bitrate settings so audio is not made larger. It samples
candidate encodes automatically before committing to the full render. The chosen
candidate replaces inherited codec-tag and FPS-cap settings, including clearing
settings the candidate does not use.

```bash
uvx vided render my-video --compress smart --compression-priority size --overwrite
```

Use `--compression-priority size` when smaller modern-playback files are more
important than H.264 compatibility. Smart compressed outputs are guarded by
default: if the encoded file would be larger than the source artifact it was
rendered from, Vided rejects the candidate and reports the size comparison,
preserving any previously accepted output. Use
`--allow-larger` only when you intentionally want a larger quality-focused
output.

For an explicit short sample, use `--sample-duration SECONDS` on `trim` or
`render`. Add `--sample-output output/probe.mp4` to choose its path;
`--sample-output` requires `--sample-duration`. Durations must be finite and positive.
Samples leave the original, full trimmed/final video, and project decisions unchanged;
sample paths cannot alias those artifacts or transcript files.

Render a contact sheet preview:

```bash
uvx vided contact-sheet my-video --overwrite
```

## Optional Transcription

Transcribe the original audio locally, with Markdown projected onto the current
trim timeline for reading:

```bash
uvx --from 'vided[transcribe]' vided transcribe my-video
uvx --from 'vided[transcribe]' vided transcribe my-video --profile low-memory --overwrite
```

This writes `work/transcript.json` (source times) and `work/transcript.md`
(output times). If either transcript file exists, replacement requires `--overwrite`.
The default `fast`
profile uses 60-second chunks; `low-memory` uses 20-second chunks. Both use the
same int8 model; performance and memory vary by machine and recording, and
neither promises better accuracy. A successful full `vided trim` refreshes the
Markdown from the saved JSON using the new timeline,
without running the model or requiring the `transcribe` extra. Dry runs and samples
leave it unchanged. Projection filters individual words by their source starts:
cut or muted words are omitted, and readable lines split at removed intervals,
even when no word starts inside them. Source sentence/chunk boundaries remain;
contiguous audible speed changes alone do not split a line. `Left-out words`
counts excluded words, not sentences or cuts. Without a trim, Markdown explicitly
uses source time. Source-gap notes describe gaps between source word starts, not
output silence; word ends are not inferred.

The first run downloads the large model from Hugging Face; subsequent runs can
work offline with the cached model. Audio stays local; no LLM is called.
Model: [NVIDIA parakeet-tdt-0.6b-v3](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3),
licensed under CC BY 4.0. It supports 25 European languages. Times are approximate
(±0.2 s), and word end times are not provided.

## Topic Sections

After trimming and transcribing, read `my-video/work/transcript.md` and create
`my-video/sections.json` with topic starts on the output timeline:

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

Replace the example fingerprint with the value from the transcript's
`Trim timeline:` header, and use titles and times from your transcript. Entries
contain only `title` and `start` (seconds or `HH:MM:SS.sss`); the first starts at
`0` and subsequent starts increase. Each section ends at the next start, with the
last ending at the trimmed video's end. Validate and display text (default) or
YouTube chapters:

```bash
uvx vided sections my-video --format text
uvx vided sections my-video --format youtube
```

Command form: `vided sections PROJECT [--format text|youtube]`. Fix validation
errors before proceeding. Review sections after re-trimming; the old fingerprint
and start times may no longer apply. Short sections and starts away from
transcript lines produce warnings. vided does not check YouTube's chapter rules.

Embed approved sections as MP4 chapters with `vided render my-video --chapters`.
This validates `sections.json` before rendering and writes `work/chapters.ffmeta`.
Chapters work with every full render path and `--output`; `--dry-run` prints the
single ffmpeg command, chapter metadata input included, without writing files. Sample
renders (`--sample-duration`) omit chapters.

Split the final video into one file per section (including its blur redactions):

```bash
uvx vided render my-video --overwrite
uvx vided split my-video
```

`vided split PROJECT [--final-video PATH] [--overwrite]` validates `sections.json`
and re-encodes `output/final.mp4` by default with the project render settings. It writes
`output/sections/01-introduction.mp4`, `02-demo.mp4`, and so on. Titles become
lowercase ASCII slugs (accents normalized, punctuation replaced by hyphens;
`section` if empty). Existing files require `--overwrite`.
Exports are published as a complete set: renamed/deleted sections disappear only
after all replacements encode successfully. `.vided-sections.json` records the
owned files; unrelated files are preserved unless they occupy an explicitly
overwritten file destination. Without a manifest, existing files are unowned and
preserved unless explicitly overwritten. Directories at owned or destination filenames
are never removed; move them aside first. The sections directory must not be a symlink.
Do not edit the ownership manifest or run simultaneous exports. Publication uses
staging and rollback, not crash-atomic directory exchange; a failed rollback
reports the preserved backup path for recovery.

To split a custom final render:

```bash
uvx vided render my-video --output output/custom-final.mp4
uvx vided split my-video --final-video output/custom-final.mp4
```

`--final-video` accepts project-relative or absolute paths. The selected file must
be a final render matching the current output timeline; split does not infer or
adjust its timeline. A missing explicit file fails without falling back to the default.

## Titles and Text Overlays

Sections are the video's outline: they drive chapters, split files, and (with
`--section-titles`) on-screen topic banners. Overlays carry other on-screen
information, such as an opening title, names, terms, or shortcuts. To show topics
on screen, use section titles rather than repeating them as overlays.

Create an optional `my-video/overlays.json` using the same output-timeline
fingerprint as `sections.json`:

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

Copy the current fingerprint from `work/transcript.md` and choose text and starts
from your transcript. Text uses the bundled Inter font. Starts and durations accept
seconds or `HH:MM:SS.sss`; duration defaults to 3 seconds for titles and 4 for
lower-thirds, clipped at the trimmed end. Optional `theme` is `dark` (default) or
`light`. Titles use `background: "solid"` (default) or `"dim"`; lower-thirds use
`position` in any of the four corners (default `bottom-left`).

Overlays cover existing video; they do not add time. Full trims warn if either sidecar is stale;
review its times before updating the fingerprint. `vided render` automatically burns
in its titles and lower-thirds, including sample renders. Text-fit checks run before
Pillow writes full-frame RGBA images to `work/overlays/NN.png`. Overlays fade in/out
and appear after redactions, before compression scaling/fps.

Inspect or preview overlays before rendering:

```bash
uvx vided overlays my-video
uvx vided overlays my-video --preview --overwrite
# Include generated section banners, matching render --section-titles:
uvx vided overlays my-video --section-titles --preview --overwrite
```

`vided overlays PROJECT` validates overlays, including text fit, and prints a
`# Type Start End Text` table; warnings go to stderr. `--preview` writes one
midpoint JPG per overlay to `output/overlay-previews/NN.jpg`, using
`work/trimmed.mp4` and the same `work/overlays/NN.png` source as render. Existing
outputs require `--overwrite`. Preview contact sheets also composite active
overlays; final contact sheets do not composite them again.

Use `vided render my-video --section-titles` to burn in validated `sections.json`
titles as four-second dark, bottom-left lower-thirds, including sample renders.
No `overlays.json` is required. When present, its overlays are merged; a title starting at 0 suppresses the first section's lower-third.

## Advanced Flags

`render --render-source` accepts `trimmed` (the default) or `original`.
Trimmed rendering copies the media without re-encoding when no processing is needed.

Render from the original input and trim timeline instead of `work/trimmed.mp4`.
This is useful when `work/trimmed.mp4` was encoded as a small review artifact
but the final output should be based on the original source:

```bash
uvx vided render my-video --render-source original --compress smart --overwrite
```

Original-source renders also draw the speed indicator when `trim.speed_indicator` is
enabled in `project.json`.

If you only need automatic trimming and want `trim` to write `output/final.mp4`
directly, use `--final`:

```bash
uvx vided trim my-video --detector vad --final --overwrite
```

Use a smaller trim artifact for review:

```bash
uvx vided trim my-video --detector vad --compress smart --overwrite
```

Use `--max-fps 24` when a smaller review artifact matters more than motion
smoothness.

## Smart Compression

`--compress smart` is the recommended compression workflow for screen recordings.
It keeps the original resolution by default because downscaling is the fastest
way to make UI text fuzzy. You normally do not need `--sample-duration` with
smart compression because smart mode samples candidates automatically.

H.264 is the default for compatibility. Use `--compression-priority size` when a
smaller file matters more than broad playback support; this allows modern-codec
candidates such as H.265. Use `--max-fps` only when you want to override the
default 30fps cap; it requires `--compress smart`.

## Audio Presets

Audio presets are opt-in. By default, Vided copies audio without filtering.

```text
none        copy audio unchanged
level       normalize speech to a conservative -18 LUFS target
voice-safe  gentle voice cleanup plus the same conservative loudness target
```

List the current presets:

```bash
uvx vided audio-presets
```

Audio previews read the existing trimmed video. Without `--start`, Vided requires
parseable saved trim timeline metadata and selects up to 15 seconds by default
from the longest normal-speed, unmuted segment. Missing or invalid metadata gives
an error: pass `--start` (seconds in the trimmed video) for quick recovery without
the original source, or re-run `vided trim my-video --overwrite`.
Parseable metadata is not checked for freshness; use `--start` to choose a snippet
yourself if it no longer corresponds to the video. If no eligible segment exists,
selection warns and starts at zero.

Neither ordinary preview nor `audio-preview --dry-run` analyzes the original
source for selection. Dry-run skips preview output; media probing is still required,
and ordinary previews still encode the requested audio preset.

Choose your own preview snippet:

```bash
uvx vided audio-preview my-video --audio-preset level --start 60 --duration 15 --overwrite
```

## More Examples

These examples use `tests/fixtures/media/realistic-speech-gaps.mp4`. The `none`
audio preset preview is omitted because it is unchanged audio.

Regenerate them locally:

```bash
scripts/generate_example_media.sh
```

Regenerate and upload release assets:

```bash
scripts/generate_example_media.sh --upload
```

Release assets are stored at
https://github.com/pmbaumgartner/vided/releases/tag/examples.

**Audio detector trim, 83.1s**

https://github.com/user-attachments/assets/b3fa0e0c-a767-4ca6-a7eb-49278230bea1

**Audio preset preview: level, 12.5s**

https://github.com/user-attachments/assets/965bb188-f499-4c42-924c-1755b85d1a81

**Audio preset preview: voice-safe, 12.5s**

https://github.com/user-attachments/assets/388c075f-d94b-4cf2-bab8-cff070fc38b1

## How Trim Works

The default trim mode is `hybrid`:

- short silent sections are cut
- silent sections 1.5 seconds or longer are sped up 8x and muted
- speech/sound stays at normal speed
- default margin is 0.2 seconds

The default detector uses ffmpeg-decoded audio levels. It preserves sufficiently
loud non-speech sounds like music, game audio, room sound, and sound effects.
Use VAD when the video is mostly speech and you want speech-aware trimming:

```bash
uvx vided trim my-video --detector vad --overwrite
```

Use `--vad-merge-gap-seconds 0.3` to merge speech gaps up to 0.3 seconds.
The neighboring `--vad-min-speech-ms`, `--vad-min-silence-ms`, and
`--vad-speech-pad-ms` options use milliseconds instead.

Trimmed outputs contain only rendered video and audio streams. Subtitle streams,
data streams, and chapters are omitted so they cannot extend the reported
duration.

The saved trim mapping contains only ordered source intervals, speed, and mute
choices. Output positions are derived at full precision; the nominal mapping
duration is separate from the encoded media duration. Invalid mappings are
rejected rather than treated as an untrimmed video.

## Project Files

Vided is file-based. A project keeps the original input, trim output, generated
frames, redaction data, and rendered outputs together:

```text
my-video/
  project.json
  redactions.json
  overlays.json            # optional titles and lower-thirds
  input/original.mp4
  work/trimmed.mp4
  work/frames/
  output/contact-sheet-preview.jpg
  output/final.mp4
  output/contact-sheet.jpg
```

With VAD, Vided also writes `work/vad.wav` and `work/vad_ranges.json`.

`project.json` holds the probed source video, the `trim`, `render`, `frames`, and
`audio` settings that commands use unless an option overrides them, and the saved
`trim_timeline`. Omitted settings take their defaults; unknown fields and invalid
values fail validation whenever a command loads the project.

The UI displays output time, but `redactions.json` stores `source_start` and
`source_end` with `timeline: "source"`. Each redaction needs a unique string `id`,
and rectangles use the source video pixels recorded in `project.json`. Rendering
projects these intervals through the current trim, then applies buffers in output
seconds. Retrims therefore keep redactions on the same source moments without manual
fingerprint edits. If a retrim restores previously cut footage, Vided prints a notice
to review it with `vided ui PROJECT`. UI thumbnails regenerate automatically when the
trim fingerprint changes, even if the duration stays the same.

Trim and render encode to temporary sibling candidates (requested chapters included),
probe and validate, then publish. The `trim --final` copy also stages and validates
before replacing an existing final video. Caught replacement/metadata failures roll back to
the last accepted media and trim metadata. This is not crash-atomic across files or
safe for concurrent writers; failed rollback reports retained recovery backups.
Optional transcript/annotation refresh failures warn after successful publication.

## Commands

Use command help for details:

```bash
uvx vided --help
uvx vided init --help
uvx vided trim --help
uvx vided transcribe --help
uvx vided overlays --help
uvx vided ui --help
uvx vided contact-sheet --help
uvx vided render --help
uvx vided audio-preview --help
```

Main commands:

```text
init            create a one-video project
trim            remove or speed up silence
transcribe      optionally transcribe original audio locally
overlays        validate overlays and optionally write preview stills
ui              open the local redaction UI
contact-sheet   render a preview or final contact sheet
render          render final video output
audio-presets   list audio presets
audio-preview   render a short audio preset preview
doctor          check ffmpeg/ffprobe and optional onnx_asr availability
install-skill   install the packaged coding-agent skill
```

When diagnosing local setup or `ffmpeg` problems, run:

```bash
uvx vided doctor
```

## Limitations

- Rectangles are fixed. There is no object tracking.
- Review newly restored footage after changing trim settings: source-time
  redactions cannot cover sensitive content that was never reviewed.
- The UI uses frame thumbnails plus contact sheet previews. It is not a full
  video editor.
- Thumbnails and contact sheets seek the first video frame at or after each
  displayed timestamp (within one frame on constant-frame-rate video). Requests
  after the last frame are omitted. Extraction seeks each sample separately;
  dense sampling of long videos takes longer. This is not for frame-perfect cuts.
- Rotation metadata and unusual pixel aspect ratios are not normalized.
- The local UI server binds to `127.0.0.1` by default. Browser saves require same-origin
  JSON requests. Do not expose it publicly.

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
