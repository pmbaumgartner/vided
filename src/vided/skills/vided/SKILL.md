---
name: vided
description: Use when working with vided, a local CLI that trims silence from videos and screen recordings, blurs rectangular regions, transcribes speech locally, and adds chapters, per-section files, titles, and text overlays before rendering a final, optionally compressed video.
---

# Vided

Vided turns one source video into a project folder, trims or speeds up silence, blurs fixed
rectangles chosen in a browser UI, and renders `output/final.mp4`. Everything runs locally with
ffmpeg.

## Running Vided

- Use `uvx vided ...`. Use `uv tool install vided` only when the user wants a persistent command,
  and `uv run vided ...` only inside the vided repository.
- Check `uvx vided <command> --help` before using an option not shown here.
- Vided is a CLI, not a Python library; do not import its modules.
- Commands refuse to replace existing outputs without `--overwrite`. New media is validated before
  it replaces the old file, so a failed run keeps the last good output.
- Relative paths in options such as `--output` are relative to the current directory, not the
  project. `--dry-run` prints what a command would do without writing files.
- Errors name the bad file or input and, when another command must run first, the exact command.
  Fix the input and rerun; do not edit generated media or `project.json` `trim_timeline` by hand.
- Run `uvx vided doctor` only when diagnosing missing ffmpeg/ffprobe or setup problems.
- ffmpeg warnings such as `deprecated pixel format used` are harmless if the command prints its
  output path.

## Workflow

1. Create the project. Use the folder name the user gives; otherwise vided names it after the
   input file.

   ```bash
   uvx vided init /path/to/input.mp4 project-dir
   ```

2. Trim. Always run this step: later commands read `work/trimmed.mp4`. Pick settings from
   [Trim settings](#trim-settings).

   ```bash
   uvx vided trim project-dir --detector vad --overwrite
   ```

3. Redact, if the user needs areas blurred. See [Redactions](#redactions).

4. Optional transcript, sections, and overlays. Use these only when the user asks for chapters,
   section files, titles, or on-screen text. Get the user's approval before rendering them.

5. Render. Add `--compress smart` when the user wants a smaller file.

   ```bash
   uvx vided render project-dir --overwrite
   uvx vided render project-dir --compress smart --overwrite
   ```

6. Review the result and report the exact output path.

   ```bash
   uvx vided contact-sheet project-dir --source final --overwrite
   ```

   Open `output/contact-sheet-final.jpg` to check it.

## Trim Settings

- `--detector vad` for speech: narration, interviews, demos, lectures.
- `--detector loudness` (default) when non-speech sound matters: music, game audio, sound effects.
- `--mode hybrid` (default) cuts gaps under `--long-gap` (1.5 s) and plays longer gaps at 8x,
  muted. `cut` removes all gaps, `speed` speeds up all gaps, and `keep` trims nothing. Use `keep`
  when the user only wants redactions, overlays, or compression.
- `--gap-speed N` changes 8x; `--no-mute-gaps` keeps gap audio; `--speed-indicator` shows a ▶▶ 8x
  badge during sped-up gaps of at least `--speed-indicator-min-duration` (1 s of output).
- Loudness detector only: `--loudness-threshold` (`0.04`, `4%`, or `-28dB`); `--loudness-margin`
  (default `0.2s`, or `BEFORE,AFTER`; negative cuts into the sound) pads around sound;
  `--loudness-smooth SILENCE,SOUND` (default `0.2s,0.1s`) bridges short silences and ignores short
  sounds.
- VAD only: `--vad-threshold`, `--vad-min-speech`, `--vad-min-silence`, `--vad-speech-pad`,
  `--vad-merge-gap`.

A trim saves the flags it ran with to `project.json` `trim`; re-trims and `render --source
original` reuse them, so pass only what changes. Dry runs and samples save nothing. One setting has
no flag: `trim.vad.manual_keep_ranges` (source ranges like `{"source_start": 10, "source_end": 20}`
that VAD keeps).

Times, in flags and files, are seconds (`12.5`), a duration with a unit (`250ms`, `1.5s`), or
`HH:MM:SS.sss`. Project files use source times (in the original recording), named
`source_start`/`source_end`, so they survive re-trims. Flags such as `--sample-start` use output
time (in the trimmed video).

## Redactions

The user draws redactions in a browser UI:

```bash
uvx vided ui project-dir
```

The command is a local server that runs until Ctrl+C. Start it in the background, or give the user
the command. Tell them the URL (`http://127.0.0.1:8765/` by default; `--port` changes it,
`--no-open` skips opening a browser). Steps: click a thumbnail where the redaction starts, click
**Set start**, draw the rectangle, click a thumbnail where it ends, click **Add redaction**. Edits
autosave to `redactions.json`. Wait for the user to finish, then stop the server.

Check placement without a full render:

```bash
uvx vided contact-sheet project-dir --overwrite
```

Open `output/contact-sheet-trimmed.jpg`: each redaction appears as an outlined blur region. For
denser thumbnails in the UI, use `--frame-interval 0.5`; frame options are saved for later runs.

Write `redactions.json` directly only when the user gives source-video times and pixel
coordinates. Each entry needs a unique string `id`, `source_start` and `source_end` in source
seconds, and `rect` `{x, y, w, h}` in source pixels (`project.json` `media_info.width`/`height`).
Optional `style` is `{"type": "blur", "strength": "medium"}` (default; `low`, `medium`, or `high`)
or `{"type": "solid", "color": "black"}`;
optional `buffer_pre`/`buffer_post` (seconds) override `defaults` (0.5 s in new projects).
Unknown fields fail validation. Run `uvx vided validate project-dir` and `contact-sheet` afterward
to verify.

## Transcript and Sections

Transcribe after trimming:

```bash
uvx --from 'vided[transcribe]' vided transcribe project-dir
```

The first run downloads a model; audio stays local. Read `work/transcript.md`, not
`work/transcript.json`. Each line reads `[source HH:MM:SS.s | output HH:MM:SS.s] text`: write the
source time into project files; the output time is where the line plays in `work/trimmed.mp4`.
Times are approximate (±0.2 s) and have no word end times.
`--profile low-memory` uses less memory; `--overwrite` transcribes again.

Proposing sections:

- Under 10 minutes: propose sections only when chapters or split files are requested.
- 10–30 minutes: propose 3–10 topic sections.
- Start each section at a transcript line's source time, preferably a line after a pause. The
  first section starts at `0`, even if the first line starts later.
- Use short titles drawn from the transcript; do not invent topics.

Write `sections.json` in the project root:

```json
{
  "schema_version": 1,
  "times": "source",
  "sections": [
    {"title": "Introduction", "source_start": 0},
    {"title": "Demo", "source_start": 125.4}
  ]
}
```

Entries contain only `title` and `source_start`, in increasing order. Validate with
`uvx vided sections project-dir` (or `--format youtube`); its table shows where each section falls
in the trimmed video. Fix errors and present the sections for approval. Then, as requested:

```bash
uvx vided render project-dir --chapters --overwrite        # embed MP4 chapters
uvx vided render project-dir --section-titles --overwrite  # on-screen topic banners
uvx vided split project-dir                                # output/sections/01-<slug>.mp4, ...
```

`split` re-encodes `output/final.mp4`, so render first; use `--final-video PATH` for a render
written with `--output`. Existing section files require `--overwrite`.

## Titles and Overlays

Sections are the only outline. For topics on screen, propose `--section-titles` (recommended for
videos of 10 minutes or more); do not add callouts that repeat or subdivide section topics.
Otherwise propose:

- One opening `title` at `0` naming the subject. Add a `subtitle` with speaker or date only when
  the transcript names them.
- A few callouts for what the outline lacks: names or roles, defined terms, numbers, keyboard
  shortcuts, URLs. Use 2–6 words, not sentences. Avoid the corner of a section banner showing at
  the same time.
- Transcript line starts locate passages, not exact phrases. For a quoted phrase, find when it
  is spoken in `work/trimmed.mp4` and add its offset from the line's output time to the line's
  source time (within a normal-speed line both advance together). Choose the duration, in seconds
  of the final video, from the narration so it stays up through the phrase.

`overlays.json` uses the sections envelope with an `overlays` list:

```json
{
  "schema_version": 1,
  "times": "source",
  "overlays": [
    {"type": "title", "text": "Exploring the Universe", "subtitle": "NASA · 1976", "source_start": 0, "duration": 3, "background": "dim"},
    {"type": "callout", "text": "Light-years", "source_start": 12, "corner": "bottom-left"}
  ]
}
```

Fields: `type` (`title` or `callout`), `text`, and `source_start` are required. Optional:
`subtitle`; `duration` (output seconds; default 3 s titles, 4 s callouts); `theme` `dark` (default) or `light`; titles only,
`background` `solid` (default) or `dim`; callouts only, `corner` (default `bottom-left`). Unknown
fields fail validation. Overlays cover video; they do not add time.

Preview before rendering, including `--section-titles` if proposed:

```bash
uvx vided overlays project-dir --section-titles --preview --overwrite
```

This validates text fit, prints a table, and prints warnings to stderr (short durations, overlaps,
titles covering speech). Open every `output/overlay-previews/NN.jpg`; check that no two labels name
the same topic. Present the table and previews for approval. After approval, render (adding
`--section-titles` if agreed; `overlays.json` applies automatically), then play the result around
each overlay with audio to check timing and adjust if needed.

## Re-trimming

- Redactions are stored in source time and follow the same moments automatically. If vided warns
  `Restored ... of previously removed footage`, tell the user: restored footage may need new
  redactions.
- `work/transcript.md` refreshes automatically after a full trim.
- `sections.json` and `overlays.json` are in source time and follow their moments too. A start in
  removed footage moves to the next kept moment; a section or overlay whose footage is removed
  entirely is skipped with a warning. Re-run `vided overlays --section-titles --preview` to
  recheck placement.
- A redaction UI page opened before a re-trim refuses to save; reload it.

## Other Options

Render options:

- `--compress smart` keeps native resolution, caps at 30fps, keeps H.264, and test-encodes samples
  to choose settings. It fails rather than produce a file larger than its source; add
  `--allow-larger` only if the user accepts that. `--compression-priority size` allows H.265 (less
  compatible). `--max-fps 24` (smart only) for smaller files with less smooth motion.
- `--output PATH` writes somewhere other than `output/final.mp4` (relative to the current
  directory).
- `--source original` replays the saved trim, including its speed indicator, on the original
  input. Use it when `work/trimmed.mp4` was made small with `trim --compress smart`.
- `--sample-duration 10` (also on `trim`) writes a short sample without touching the full output;
  `--sample-start` picks where it starts (output time) and `--sample-output PATH` names it.
- `--dry-run` prints the ffmpeg command without writing files.

Audio presets: `none` (default, copy), `level` (normalize to -18 LUFS), `voice-safe` (gentle voice
cleanup plus the same target). A full render saves its preset for later renders. Preview before
rendering when audio quality matters:

```bash
uvx vided audio-preview project-dir --audio-preset voice-safe --overwrite
uvx vided render project-dir --audio-preset voice-safe --overwrite
```

The preview picks up to 15 s of the longest normal-speed stretch; pass `--sample-start` (output
time) and `--sample-duration` to choose one. If it reports that it needs the saved trim, rerun
`trim`; it reuses the saved settings.

Shortcut: `trim --final` then renders `output/final.mp4` as `render` would, applying redactions and
overlays.

## Reporting

When telling the user what to do next, give exact commands and paths. Point them to the files to
review: contact sheets, overlay previews, and `output/final.mp4`.
