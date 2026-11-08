import { createAutosave } from "./autosave.js";
import { drawCanvas, showFrame } from "./canvas.js";
import { installFilmstrip, renderFilmstrip, revealActiveThumb, updateFilmstrip } from "./filmstrip.js";
import { completeGesture, installGestures, updateCursor } from "./gestures.js";
import { installKeyboard } from "./keyboard.js";
import { draftStatus, installActionBar, renderActionBar, renderSelectionPanel } from "./panels.js";
import { installRedactionList, renderRedactionList, revealSelectedRow, updateRedactionList } from "./redaction-list.js";
import { blurStyle, bufferValues, installSettings, showBuffers } from "./settings.js";
import {
  acceptServerView,
  currentFrame,
  fmtTime,
  nearestFrameIndex,
  redactionById,
  redactions,
  state,
} from "./state.js";

const projectMeta = document.getElementById("projectMeta");
// Seconds between thumbnails; a draft started and ended on one frame spans one interval.
let frameInterval = null;

const autosave = createAutosave({
  async save() {
    const response = await fetch("/api/redactions", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(state.document),
    });
    if (!response.ok) {
      const payload = await response.json().catch(() => ({}));
      const message = payload.error || `Save failed: ${response.status}`;
      // 409: the project was re-trimmed, so this page's output times are stale.
      if (response.status === 409) alert(message);
      throw new Error(message);
    }
    return response.json();
  },
  onSaved(document) {
    acceptServerView(document);
    refresh({ rebuildList: true });
  },
});

// One refresh boundary for editor state changes. Rendering never persists changes.
function refresh({ rebuildList = false } = {}) {
  if (rebuildList) renderRedactionList();
  updateRedactionList();
  updateFilmstrip();
  drawCanvas();
  updateCursor();
  renderActionBar();
  renderSelectionPanel();
}

// Every document change autosaves.
function commit() {
  autosave.change();
  refresh({ rebuildList: true });
}

function selectFrame(index, { scrollAlign = "nearest" } = {}) {
  if (index < 0 || index >= state.frames.length) return;
  state.currentIndex = index;
  refresh();
  revealActiveThumb(scrollAlign);
  showFrame(state.frames[index], () => {
    drawCanvas();
    updateCursor();
  });
}

function jumpTo(seconds) {
  selectFrame(nearestFrameIndex(seconds), { scrollAlign: "center" });
}

// Selection changes and edit termination discard any unfinished gesture.
function setSelection(id, editingId = null) {
  state.selectedId = id;
  state.editingId = editingId;
  state.gesture = null;
  showBuffers(redactionById(id));
}

function selectRedaction(id, { scrollRow = false } = {}) {
  if (state.selectedId !== id) setSelection(id);
  refresh();
  if (scrollRow) revealSelectedRow();
}

function jumpToRedaction(id) {
  if (state.selectedId !== id) setSelection(id);
  jumpTo(redactionById(id).output_start);
}

function startEdit(id) {
  setSelection(id, id);
  jumpTo(redactionById(id).output_start);
}

function stopEdit() {
  setSelection(state.selectedId);
  refresh();
}

function toggleEdit(id) {
  if (state.editingId === id) {
    stopEdit();
  } else {
    startEdit(id);
  }
}

function deleteRedaction(id) {
  state.document.redactions = redactions().filter((redaction) => redaction.id !== id);
  if (state.selectedId === id) setSelection(null);
  commit();
}

function setDraftStart() {
  const frame = currentFrame();
  if (state.editingId || !frame) return;
  state.draft.startSeconds = frame.time;
  refresh();
}

function clearDraft() {
  state.draft = { startSeconds: null, rect: null };
  state.gesture = null;
  refresh();
}

let redactionCounter = 0;

function newRedactionId() {
  redactionCounter += 1;
  return `redaction_${Date.now().toString(36)}_${redactionCounter.toString(36).padStart(2, "0")}`;
}

function saveDraft() {
  const frame = currentFrame();
  if (state.editingId || !frame) return;
  if (state.draft.startSeconds === null) {
    alert("Set a start frame first.");
    return;
  }
  if (!state.draft.rect) {
    alert("Draw a rectangle first.");
    return;
  }

  const start = Math.min(state.draft.startSeconds, frame.time);
  let end = Math.max(state.draft.startSeconds, frame.time);
  if (end <= start) end = start + frameInterval;

  redactions().push({
    id: newRedactionId(),
    output_start: Number(start.toFixed(6)),
    output_end: Number(end.toFixed(6)),
    ...bufferValues(),
    rect: state.draft.rect,
    style: blurStyle(),
  });
  redactions().sort((a, b) => a.output_start - b.output_start);
  state.draft = { startSeconds: null, rect: null };
  commit();
}

function submit() {
  if (state.editingId) {
    completeGesture();
    stopEdit();
  } else {
    saveDraft();
  }
}

function cancel() {
  if (state.editingId) {
    stopEdit();
  } else {
    clearDraft();
  }
}

async function loadProject() {
  const response = await fetch("/api/project");
  if (!response.ok) {
    throw new Error(`Failed to load project: ${response.status}`);
  }
  const payload = await response.json();
  state.document = payload.document;
  state.frames = payload.frames;
  frameInterval = payload.frame_interval;
  acceptServerView(payload.document);

  const { width, height, duration } = state.video;
  projectMeta.textContent = `${width}×${height}, ${fmtTime(duration)}, ${state.frames.length} thumbnails`;

  installSettings(commit);
  installFilmstrip(selectFrame);
  installRedactionList({ select: selectRedaction, edit: toggleEdit, jump: jumpToRedaction, delete: deleteRedaction });
  installActionBar({ setDraftStart, saveDraft, cancel });
  installGestures({ refresh, commit, selectRedaction, setSelection });
  installKeyboard({ selectFrame, setDraftStart, submit, cancel });

  renderFilmstrip();
  refresh({ rebuildList: true });
  selectFrame(0);
}

loadProject().catch((error) => {
  projectMeta.textContent = error.message;
  draftStatus.textContent = "Could not load project.";
});
