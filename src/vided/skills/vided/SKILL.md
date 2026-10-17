---
name: vided
description: Use when working with vided, a local CLI for speeding up silent video sections, annotating rectangular blur redactions, rendering final videos, audio preset previews, and producing contact sheets.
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
   with source subtitle streams, data streams, and chapters omitted.

```bash
uvx vided trim project-dir --detector vad --overwrite
```

4. Open the annotation UI to review frames and draw rectangular redaction regions. If thumbnails are
   missing, the UI command generates them from the trimmed video.

```bash
uvx vided ui project-dir
```

5. Render a contact sheet preview when reviewing redaction placement. Preview sheets sample the
   trimmed video and show translucent outlined blur regions, so they are faster than rendering a
   full final video.

```bash
uvx vided contact-sheet project-dir --overwrite
```

6. Render the final video after trimming and redactions are ready. Vided copies when no video work
   is needed; otherwise it renders from `work/trimmed.mp4`. When the user wants a smaller screen
   recording, use smart compression as the final-render variant.

```bash
uvx vided render project-dir --overwrite
uvx vided render project-dir --compress smart --overwrite
```

7. Optional: render a contact sheet from the final video.

```bash
uvx vided contact-sheet project-dir --source final --overwrite
```

Optional local transcription is available with
`uvx --from 'vided[transcribe]' vided transcribe project-dir`.
It downloads a model on first use and writes `work/transcript.json` in source time
and `work/transcript.md` in output time. Use `--overwrite` to regenerate;
`--profile low-memory` selects 20-second rather than default 60-second chunks.
Audio stays local; timestamps are approximate (±0.2 s), without word end times.

## Useful Variations

Use the default audio-level detector when sufficiently loud non-speech sound should stay in the
output:

```bash
uvx vided trim project-dir --overwrite
```

Use VAD-based trimming when the important content is mostly spoken words:

```bash
uvx vided trim project-dir --detector vad --overwrite
```

Tune UI frame generation when the user needs denser or wider thumbnails:

```bash
uvx vided ui project-dir --frame-interval 0.5 --thumbnail-width 960 --regenerate-frames
```

Render to a specific output path when the user asks for a named artifact:

```bash
uvx vided render project-dir --output output/custom-final.mp4 --overwrite
```

Render from the original input and trim timeline when the trimmed review file was encoded small
but the final output should be based on the original source:

```bash
uvx vided render project-dir --render-source original --compress smart --overwrite
```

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

Smart compression keeps native resolution, caps high-FPS recordings to 30fps by default,
uses H.264 unless `--compression-priority size` is selected, and avoids increasing audio
bitrate. It samples candidate encodes automatically before committing to the full render. Use
`--max-fps 24` for smaller review artifacts when motion smoothness matters less. Compressed
outputs fail by default if the encoded file would be larger than its source; use `--allow-larger`
only when a larger quality-focused output is intentional.

Render a final-video contact sheet from a custom final video:

```bash
uvx vided contact-sheet project-dir --source final --final-video output/custom-final.mp4 --overwrite
```

Preview a small audio preset before rendering. Without `--start`, vided chooses the longest
normal-speed unmuted segment from the trim timeline and previews up to 15 seconds. If timeline
metadata is missing or stale, audio preview rebuilds it from the current trim plan:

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
- Treat Vided as a CLI tool, not as a Python library dependency.
- FFmpeg media commands show warnings and errors only; routine encoding logs and progress
  statistics are suppressed.
- Invalid media settings, time ranges, and redaction geometry are validation errors. Use finite,
  non-negative times, ordered ranges, and positive rectangle dimensions; correct the input before retrying.
- Do not edit generated media by hand. Use vided commands to create projects, trim, review, and
  render.
- `project.json` stores source-to-output trim segments, including speed and mute flags.
  Internal projection uses half-open source intervals; cut times have no output time, while
  muted times still project. Without a trim timeline, use source times (no trim). Timeline
  fingerprints are the first 12 SHA-256 hex characters of sorted-key, compact segment JSON.
- Preserve the project directory as the source of truth: input media, work files, redaction JSON,
  final video, and contact sheets are all organized under that project.
- When reporting next steps to a user, include exact commands and paths.
