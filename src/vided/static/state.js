// Editor state shared across modules. State owned by a single module (autosave
// bookkeeping, filmstrip dragging, blur strength) stays private to that module.
export const state = {
  document: null, // The editable redactions document; autosave PUTs it verbatim.
  resolved: new Map(), // Redaction id -> effective timing from the latest accepted response.
  video: null, // Output video {width, height, duration} from the latest accepted response.
  frames: [],
  currentIndex: 0,
  draft: { startSeconds: null, rect: null }, // rect is in video pixels.
  selectedId: null,
  editingId: null, // When set, equals selectedId.
  gesture: null, // null | draw | move | resize; see gestures.js.
};

// Resolved timing and video metadata are response-only views; they are never
// written into the editable document.
export function acceptServerView(payload) {
  state.video = payload.redactions.video;
  state.resolved = new Map(
    payload.redactions.redactions.map((redaction, index) => [redaction.id, payload.resolved_redactions[index]]),
  );
}

export function fmtTime(seconds) {
  const mins = Math.floor(seconds / 60);
  return `${mins}:${(seconds - mins * 60).toFixed(2).padStart(5, "0")}`;
}

export function currentFrame() {
  return state.frames[state.currentIndex] || null;
}

export function redactions() {
  return state.document.redactions;
}

export function redactionById(id) {
  return redactions().find((redaction) => redaction.id === id) || null;
}

export function redactionNumber(redaction) {
  return redactions().indexOf(redaction) + 1;
}

export function effectiveTimeRange(redaction, separator = " → ") {
  const timing = state.resolved.get(redaction.id);
  return timing
    ? `${fmtTime(timing.effective_start_seconds)}${separator}${fmtTime(timing.effective_end_seconds)}`
    : "Resolving timing…";
}

export function isVisibleAt(redaction, time) {
  const timing = state.resolved.get(redaction.id);
  return Boolean(timing) && time >= timing.effective_start_seconds && time <= timing.effective_end_seconds;
}

export function visibleRedactionsAt(time) {
  return redactions().filter((redaction) => isVisibleAt(redaction, time));
}

// An edit gesture previews geometry without touching the document.
export function previewRect(redaction) {
  return state.gesture?.id === redaction.id ? state.gesture.preview : redaction.rect;
}

// Overlay kinds match the CSS thumb-rect-${kind} classes. The selected
// redaction paints last so it stays on top.
export function redactionOverlaysAt(time) {
  const visible = visibleRedactionsAt(time);
  const selected = visible.find((redaction) => redaction.id === state.selectedId);
  const overlays = visible
    .filter((redaction) => redaction !== selected)
    .map((redaction) => ({ rect: redaction.rect, kind: "saved" }));
  if (selected) {
    overlays.push({ rect: previewRect(selected), kind: selected.id === state.editingId ? "editing" : "selected" });
  }
  return overlays;
}

// Index of the frame nearest to `seconds`, or -1 when there are no frames.
export function nearestFrameIndex(seconds) {
  let best = -1;
  state.frames.forEach((frame, index) => {
    if (best < 0 || Math.abs(frame.time - seconds) < Math.abs(state.frames[best].time - seconds)) {
      best = index;
    }
  });
  return best;
}

export function displayFrameRange(startSeconds, endSeconds) {
  if (state.frames.length === 0) return "—";
  const a = nearestFrameIndex(startSeconds) + 1;
  const b = nearestFrameIndex(endSeconds) + 1;
  const [start, end] = [Math.min(a, b), Math.max(a, b)];
  return start === end ? `${start}` : `${start}-${end}`;
}

export function hasDraft() {
  return state.draft.startSeconds !== null || Boolean(state.draft.rect);
}

export function isDraftReady() {
  return state.draft.startSeconds !== null && Boolean(state.draft.rect);
}

export function isFrameInDraftRange(time) {
  if (!isDraftReady()) return false;
  const current = currentFrame().time;
  const start = Math.min(state.draft.startSeconds, current);
  const end = Math.max(state.draft.startSeconds, current);
  if (end <= start) return Math.abs(time - start) < 0.000001;
  return time >= start && time <= end;
}
