---
name: vided
description: Use when working with vided, a local CLI for speeding up silent video sections, annotating rectangular blur redactions, adding titles and text overlays, rendering final videos, audio preset previews, and producing contact sheets.
---

# Vided

Vided is a local command-line tool for turning one source video into a project folder, speeding up
silent sections, adding rectangular blur redactions through a browser UI, and rendering final
output with optional audio presets. Use `uvx` so the tool can run without a project-local install.

## Invocation Policy

- Prefer `uvx vided ...` for normal user workflows. `uvx` is the short form of
  `uv tool run`, so it runs Vided as an isolated command-line tool.
- Use `uv tool install vided` only when the user wants a persistent `vided` command on PATH.
- Use `uv run vided ...` only when working inside this repository as a contributor.

Start with command help when options matter:

```bash
uvx vided --help
uvx vided <command> --help
```

## Standard Workflow

1. Optional: install the packaged skill for another agent. Skip this when this skill is already
   installed in the current agent.

```bash
uvx vided install-skill --agent codex
uvx vided install-skill --agent claude
```

2. Create a project from the original video. Use an explicit output directory when the user names
   one; otherwise vided derives a project folder from the input filename.

```bash
uvx vided init /path/to/input.mp4 --output-dir project-dir
```

3. Trim silence. Use VAD for speech-heavy videos like narration, interviews, demos, and lectures.
   Use the default audio-level detector when non-speech audio matters, such as music, game audio,
   room sound, or sound effects. Use `--overwrite` when rerunning trim so stale
   `work/trimmed.mp4` is replaced. Trimmed outputs contain only rendered video and audio streams,
   with source subtitle streams, data streams, and chapters omitted. Malformed saved trim-timeline
   metadata is rejected before encoding or replacing existing output.

```bash
uvx vided trim project-dir --detector vad --overwrite
```

4. Open the annotation UI to review frames and draw rectangular redaction regions. The UI
   generates missing thumbnails and regenerates them when their trim fingerprint differs.

```bash
uvx vided ui project-dir
```

5. Render a contact sheet preview when reviewing redaction placement. Preview sheets sample the
   trimmed video and show translucent outlined blur regions, so they are faster than rendering a
   full final video.

```bash
uvx vided contact-sheet project-dir --overwrite
```

6. For transcript-driven titles, follow transcribe → sections → overlays below and get approval
   before rendering. Otherwise skip those optional steps.

7. Render the final video after trimming, redactions, and any requested overlays are ready.
   Vided copies when no video work is needed; otherwise it renders from `work/trimmed.mp4`. When the user wants a smaller screen
   recording, use smart compression as the final-render variant.

```bash
uvx vided render project-dir --overwrite
uvx vided render project-dir --compress smart --overwrite
```

8. Optional: render a contact sheet from the final video.

```bash
uvx vided contact-sheet project-dir --source final --overwrite
```

## Transcript and sections

Transcribe after trimming so the reading copy uses the current output timeline:

```bash
uvx --from 'vided[transcribe]' vided transcribe project-dir
```

The first run downloads a model. Audio stays local. Read `work/transcript.md`,
not `work/transcript.json` (which uses source times). Use `--overwrite` to
regenerate; `--profile low-memory` selects 20-second rather than default
60-second chunks. Timestamps are approximate (±0.2 s), without word end times.
A successful full trim (`vided trim` or Python `run_trim_plan`) refreshes the
Markdown from existing transcript JSON with the new timeline, without rerunning
the model or needing the `transcribe` extra. Dry runs and samples do not refresh it.
Projection uses individual word starts: cut/muted words are omitted and lines split
at interruptions, including cut/muted intervals with no word starts. Source
sentence/chunk boundaries remain; contiguous audible speed changes do not split
lines. The omission count is excluded words, not sentences or cuts. No trim means
explicit source-time Markdown. Source-gap notes refer to source word-start gaps,
not silence in the output; do not infer word ends.

For videos under 10 minutes, propose sections only when chapters or split files
are requested. For a 10–30 minute video, propose 3–10 topic sections. Choose starts at transcript
line timestamps, preferring a line after a pause. Use short titles drawn only
from transcript content; do not invent topics. The first section must start at
`0`, even if the first transcript line starts later.

Write `sections.json` in the project root with this shape:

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

Replace the example fingerprint by copying the value of the `Trim timeline:`
header in `work/transcript.md`. Use only `title` and `start` in each section,
with starts in output seconds in increasing order. Replace the example titles
and times with transcript-based proposals.

```bash
uvx vided sections project-dir --format text
uvx vided sections project-dir --format youtube
```

Run `vided sections` and fix validation errors before proceeding. Present the
proposed sections and get user approval before rendering or splitting. If overlays
are requested, complete their preview and approval below before either operation.
After any re-trim, regenerate the Markdown transcript, review section boundaries and
the fingerprint against the new timeline, and validate again; do not simply
replace the fingerprint to bypass a stale-timeline error.

After section approval, embed MP4 chapters when requested:

```bash
uvx vided render project-dir --chapters --overwrite
```

`--chapters` validates `sections.json` before rendering and writes
`work/chapters.ffmeta`. It works with all full render paths and `--output`.
`--dry-run` prints the one ffmpeg command, chapter metadata input included;
`--sample-duration` renders omit chapters.

After section approval, split the rendered final video when requested:

```bash
uvx vided render project-dir --overwrite
uvx vided split project-dir
```

`vided split PROJECT [--final-video PATH] [--overwrite]` reads `output/final.mp4`
by default, preserving blur redactions, and re-encodes with project render settings. It validates
`sections.json` and writes `output/sections/01-<slug>.mp4`, `02-<slug>.mp4`, …
Titles become lowercase ASCII slugs with hyphens (`section` if empty).
Run `render` first if the final video is missing. Use `--overwrite` to replace
existing section files. Exports publish as a complete staged set; obsolete generated
files are removed only after successful encoding. `.vided-sections.json` tracks owned
files. Unrelated files survive unless they occupy an explicitly overwritten file destination.
Without a manifest, existing files are unowned. Directory collisions are rejected, even
with `--overwrite`; move them aside first. The sections directory cannot be a symlink.
Do not edit the manifest or run simultaneous exports. Publication rolls back ordinary
failures but is not crash-atomic;
if rollback fails, recover the prior set from the reported backup directory.

For a custom final render:

```bash
uvx vided render project-dir --output output/custom-final.mp4
uvx vided split project-dir --final-video output/custom-final.mp4
```

The selected file must be a final render matching the current output timeline;
split does not infer or adjust its timeline. Paths may be project-relative or
absolute. A missing explicit file fails without falling back to `output/final.mp4`.

## Titles and text overlays

When overlays are requested, work from `work/transcript.md` after transcription
and section planning. Its output-timeline line starts locate relevant passages,
not necessarily the moment a particular phrase is spoken. Refine overlay timing
by listening to `work/trimmed.mp4`; do not use source-time timestamps directly.
Propose:

- One opening `title` at `0` naming the subject. Add a subtitle with the speaker
  and/or date only when the transcript names them; do not invent attribution.
- `--section-titles` for videos at least 10 minutes long, using the proposed
  sections instead of duplicating their lower-thirds manually. Sections are the
  only outline: do not add lower-thirds that name or subdivide the current
  section's topic.
- A few lower-thirds for information the outline lacks: names or roles, terms the
  narration defines, numbers, keyboard shortcuts, or URLs. Use 2–6 words, not
  sentences. Prefer self-explanatory labels over isolated quotes that need
  context. Avoid the same corner during or just after a section banner. For a
  quoted phrase, align its appearance
  with the phrase itself, not the beginning of the containing sentence, and keep
  it visible through the phrase with enough reading time. Choose duration from
  the narration rather than relying on the four-second default.

Overlays cover existing video; they do not add time. Check warnings about titles
covering speech and adjust placement, duration, or background as appropriate.

`overlays.json` uses the sections envelope (`schema_version: 1`, `timeline: "output"`,
current `trim_timeline` fingerprint) with an `overlays` list. Entries require `type`
(`title` or `lower-third`), non-empty `text` (newlines allowed), and `start` in output
seconds or `HH:MM:SS.sss`. Optional `subtitle` is text. Optional `duration` accepts
seconds or the same timestamp format, must be positive, and defaults to 3 s for
titles and 4 s for lower-thirds. Durations clip to the trimmed end. `theme` is `dark`
(default) or `light`; title-only `background` is `solid` (default) or `dim`;
lower-third-only `position` is one of the four corners (default `bottom-left`).
Unknown keys are rejected. Text uses the bundled Inter font (SemiBold text,
Regular subtitle), grayscale only.

Full trims warn without failing when this sidecar is stale. Review times against
`work/transcript.md` before updating its fingerprint. Validation advises on short
durations, same-position overlaps, speed-indicator corner conflicts, and titles
covering audible transcript line/word starts (speech end times are unavailable).
Loading validates text fit against project video dimensions. Text wraps and shrinks
(to a 12 px main font minimum): up to three lines per title/subtitle block or two
per lower-third block. Unfittable text raises an error identifying the overlay.
`vided render` automatically loads `overlays.json` when present, validates it, and
writes full-frame RGBA PNGs to `work/overlays/NN.png` before compositing them.
Solid titles are opaque, dim titles have a semi-transparent full-frame background,
and lower-thirds are a translucent rounded panel with a soft shadow, transparent
elsewhere. Overlays fade in/out
for 0.25 seconds, appear after redactions and before compression scaling/fps, and
work with trimmed/original sources, audio presets, and sample renders. They do not
extend video duration.

Inspect or preview overlays before rendering:

```bash
uvx vided overlays project-dir
uvx vided overlays project-dir --preview --overwrite
# When section titles are proposed:
uvx vided overlays project-dir --section-titles --preview --overwrite
```

`vided overlays PROJECT` validates overlays, including text fit, and prints a
`# Type Start End Text` table; warnings go to stderr. `--preview` writes one
midpoint JPG per overlay to `output/overlay-previews/NN.jpg`, using
`work/trimmed.mp4` and the same `work/overlays/NN.png` source as render. Existing
outputs require `--overwrite`. Preview contact sheets also composite active
overlays; final contact sheets do not composite them again.

Run `vided overlays project-dir --preview`, fix validation errors, and review
warnings. Open the generated `output/overlay-previews/NN.jpg` images; do not rely
on the table alone. Check the merged table for two labels naming the same topic.
Present the overlay table and proposed `--section-titles`
choice to the user and get approval before rendering. Include `--section-titles`
in the preview command when proposing section banners: it uses the same merge,
opening-title suppression, fit checks, and warnings as render, even without
`overlays.json`.
Still previews verify appearance, not timing or fades. After approval, render
with `--section-titles` if agreed; sidecar overlays apply automatically. Review
playback around each overlay with audio to check context, phrase alignment,
reading time, and fades; adjust and re-render if needed.
After re-trimming, review and re-preview against the refreshed
transcript before updating the fingerprint or rendering again.

Use `vided render project-dir --section-titles` to add four-second dark,
bottom-left lower-thirds from validated `sections.json`, including sample renders.
This works without `overlays.json`; when present, its overlays are merged before
fit checks and warnings. A title at output time 0
suppresses the first section's lower-third. Titles are clipped at the output end;
missing, invalid, or stale sections fail before rendering.

## Redaction contract

`redactions.json` holds only `schema_version`, `timeline: "source"`, `defaults`, and
`redactions`. Each redaction needs a unique, non-empty string `id`, one
`source_start`/`source_end` pair, and a `rect` in pixels of the source video recorded
in `project.json` `video`; `style` and `buffer_pre_seconds`/`buffer_post_seconds` are
optional. Unknown fields fail validation. The browser authors and displays output time;
the server converts selections to source time on save. Render projects through the current trim, drops
wholly removed intervals, then applies pre/post buffers in output seconds (clipped
to output duration). Defaults remain authoritative for buffers and style.
Retrims preserve source coverage automatically, with no redaction fingerprint edits.
If newly restored footage becomes visible, review it with the printed `vided ui PROJECT`
command: previously unseen content may need additional redactions. Sections/overlays
still require output-time review and fingerprint updates after a retrim.

Move/resize geometry is a temporary preview until mouseup or Enter commits it
once and autosaves. Enter also exits editing. Escape, changing selection, or ending
the edit with Done/the edit toggle discards an unfinished gesture; a later mouseup
cannot restore it. Saved status refers to committed geometry, and unrelated saves
never persist preview geometry. UI writes require JSON, and any browser Origin must
match the local UI endpoint; unrelated web origins cannot change saved protections.

Styles must be objects with type `blur` (default) or `solid`. Blur supports only
`boxblur`, integer `luma_radius` >= 1 and integer `luma_power` >= 0; defaults are
18 and 3. Solid accepts a safe ffmpeg color string (default `black`). A redaction
without `style` uses `defaults.style`. Invalid styles fail validation before saving.
Python callers use `resolve_redactions(load_redactions(project), project.timeline)` with
`project = Project.load(root)` for effective domain objects; it does not render media.

## Useful Variations

Use the default audio-level detector when sufficiently loud non-speech sound should stay in the
output:

```bash
uvx vided trim project-dir --overwrite
```

Audio smoothing (`--smooth silence,speech`, default `0.2s,0.1s`) makes two passes:
remove speech runs shorter than the speech threshold, then fill silence runs shorter
than the silence threshold in the result. Boundary runs follow the same rules; exact
threshold lengths stay unchanged. Gap filling has the final say, even if the resulting
speech is shorter than the speech threshold. This policy does not affect VAD.

Use VAD-based trimming when the important content is mostly spoken words:

```bash
uvx vided trim project-dir --detector vad --overwrite
```

Tune speech-gap merging with `--vad-merge-gap-seconds 0.3` (seconds).
`--vad-min-speech-ms`, `--vad-min-silence-ms`, and `--vad-speech-pad-ms` use milliseconds.

Thumbnails and contact sheets use the same timestamp seek: first video frame at or
after the displayed time (within one frame on constant-frame-rate video). Requests
after the final video frame are omitted. Each sample is sought separately, so dense
sampling of long videos is slower.

Tune UI frame generation when the user needs denser or wider thumbnails:

```bash
uvx vided ui project-dir --frame-interval 0.5 --thumbnail-width 960 --regenerate-frames
```

Render to a specific output path when the user asks for a named artifact:

```bash
uvx vided render project-dir --output output/custom-final.mp4 --overwrite
```

`render --render-source` accepts `trimmed` (the default) or `original`.
Trimmed rendering copies the media without re-encoding when no processing is needed.

Render from the original input and trim timeline when the trimmed review file was encoded small
but the final output should be based on the original source:

```bash
uvx vided render project-dir --render-source original --compress smart --overwrite
```

Original-source renders also draw the speed indicator when `trim.speed_indicator` is enabled in
`project.json`.

When the user explicitly wants `trim` to write `output/final.mp4` directly, use `--final`:

```bash
uvx vided trim project-dir --detector vad --final --overwrite
```

Prefer smart compression when a user wants smaller screen recordings without downscaling UI text:

```bash
uvx vided render project-dir --compress smart --overwrite
uvx vided trim project-dir --compress smart --overwrite
uvx vided render project-dir --compress smart --compression-priority size --overwrite
```

Smart-compression estimates sample the retained, fully filtered output, including
trim/speed decisions, overlays, redactions, and audio processing. Temporary estimate
samples do not publish media or update project metadata.

Smart compression keeps native resolution, caps high-FPS recordings to 30fps by default,
uses H.264 unless `--compression-priority size` is selected, and avoids increasing audio
bitrate. It samples candidate encodes automatically before committing to the full render.
The selected candidate replaces inherited codec-tag and FPS-cap settings, clearing unused ones. Use
`--max-fps 24` for smaller review artifacts when motion smoothness matters less. Compressed
outputs fail by default if the encoded file would be larger than its source; use `--allow-larger`
only when a larger quality-focused output is intentional. Trim/render publish validated
sibling candidates only after encoding (requested chapters included). Failed replacements
preserve accepted media and trim metadata; optional derived refresh failures warn after
success. Recovery covers caught failures, not crashes or concurrent writers. Failed rollback
reports retained backup paths. `trim --final` also stages and validates its copy before
replacing the final destination; copy/probe failure leaves the prior final usable.

For a short sample, use `--sample-duration SECONDS` with `trim` or `render`.
An optional `--sample-output output/probe.mp4` chooses the sample path and requires
`--sample-duration`. Durations must be finite and positive. Samples preserve original
input, full trimmed/final video, and project decisions; destinations cannot alias these
artifacts or transcript files.

Render a final-video contact sheet from a custom final video:

```bash
uvx vided contact-sheet project-dir --source final --final-video output/custom-final.mp4 --overwrite
```

Preview a small audio preset before rendering. Previews read the existing trimmed video.
Without `--start`, vided requires parseable saved trim timeline metadata, chooses the longest
normal-speed unmuted segment, and previews up to 15 seconds by default. Missing or invalid
metadata gives an error: pass `--start` in trimmed-video seconds for quick recovery without
the original source, or re-run `vided trim project-dir --overwrite`. Parseable metadata is
not checked for freshness; use `--start` to choose a snippet yourself if it no longer matches
the video. If no eligible segment exists, vided warns and starts at zero.

Neither ordinary preview nor `audio-preview --dry-run` analyzes the original source for
selection. Dry-run skips preview output, not media probing; ordinary previews still encode
the requested audio preset.

```bash
uvx vided audio-preview project-dir --audio-preset voice-safe --overwrite
uvx vided audio-preview project-dir --audio-preset level --start 60 --duration 15 --overwrite
```

Available presets are intentionally small: `none` copies audio unchanged, `level` normalizes speech
to a conservative target, and `voice-safe` adds gentle voice cleanup before the same loudness target.
Use `uvx vided audio-presets` for the current list.

Render with an audio preset only after previewing when audio quality matters:

```bash
uvx vided render project-dir --audio-preset voice-safe --overwrite
```

Check local dependencies only when diagnosing setup or ffmpeg problems:

```bash
uvx vided doctor
```

## Agent Guidance

- Prefer the README and `uvx vided <command> --help` over guessing flags or file layout.
- Treat Vided as a CLI tool, not as a Python library dependency. Python modules
  are internal implementation details, not a supported library API.
- FFmpeg media commands show warnings and errors only; routine encoding logs and progress
  statistics are suppressed.
- Invalid media settings, time ranges, and redaction geometry are validation errors. Use finite,
  non-negative times, ordered ranges, and positive rectangle dimensions; correct the input before retrying.
- Every command validates the whole `project.json` (`trim`, `render`, `frames`, `audio`,
  `trim_timeline`) on load: omitted settings take defaults, unknown fields are errors.
- Do not edit generated media by hand. Use vided commands to create projects, trim, review, and
  render.
- `project.json` stores authoritative source intervals, speed, and mute flags, not independent
  output offsets. Output positions are derived without display rounding; nominal mapping duration
  is separate from measured encoded duration. Intervals must be finite, positive, ordered, and
  non-overlapping. Invalid metadata is not an identity mapping.
  Internal projection uses half-open source intervals; cut times have no output time, while
  muted times still project. Output-point inverse projection also uses half-open spans: a cut
  boundary selects the following retained source span, and the final output endpoint is excluded.
  Interval-end projection explicitly selects the preceding span instead. Source intervals crossing
  cuts project to one contiguous output interval, or nothing when fully cut.
  Without a trim timeline, use source times (no trim). Fingerprints
  identify normalized segment decisions, not media paths or arbitrary JSON formatting.
- Preserve the project directory as the source of truth: input media, work files, redaction JSON,
  final video, and contact sheets are all organized under that project.
- When reporting next steps to a user, include exact commands and paths.
