import {
  currentFrame,
  displayFrameRange,
  effectiveTimeRange,
  fmtTime,
  hasDraft,
  isDraftReady,
  previewRect,
  redactionById,
  redactionNumber,
  state,
} from "./state.js";

const currentFrameLabel = document.getElementById("currentFrameLabel");
const currentTimeLabel = document.getElementById("currentTimeLabel");
export const draftStatus = document.getElementById("draftStatus");
const setStartButton = document.getElementById("setStartButton");
const saveDraftButton = document.getElementById("saveDraftButton");
const clearDraftButton = document.getElementById("clearDraftButton");
const selectionPanel = document.getElementById("selectionPanel");

export function installActionBar({ setDraftStart, saveDraft, cancel }) {
  setStartButton.addEventListener("click", setDraftStart);
  saveDraftButton.addEventListener("click", saveDraft);
  clearDraftButton.addEventListener("click", cancel);
}

function rectLabel(rect) {
  return `x ${rect.x}, y ${rect.y}, ${rect.w}x${rect.h}`;
}

function setShortcutButton(button, label, shortcut, ariaShortcut, ariaLabel) {
  const key = document.createElement("kbd");
  key.textContent = shortcut;
  button.replaceChildren(document.createTextNode(`${label} `), key);
  button.setAttribute("aria-keyshortcuts", ariaShortcut);
  button.setAttribute("aria-label", ariaLabel);
}

function draftStatusText() {
  const { startSeconds, rect } = state.draft;
  if (state.frames.length === 0) return "No thumbnails found. Restart `vided ui` to regenerate them.";
  if (startSeconds === null) return rect ? "Rectangle drawn · Set start" : "Ready";
  if (rect) return "Draft ready · Choose end frame";
  return `Start ${fmtTime(startSeconds)} · Draw rectangle`;
}

export function renderActionBar() {
  const frame = currentFrame();
  if (frame) {
    currentFrameLabel.textContent = `Frame ${frame.index + 1}`;
    currentTimeLabel.textContent = fmtTime(frame.time);
  }

  const editing = redactionById(state.editingId);
  draftStatus.classList.toggle("edit-active", Boolean(editing));
  setStartButton.hidden = Boolean(editing);
  saveDraftButton.hidden = Boolean(editing);
  clearDraftButton.classList.toggle("danger", !editing);

  if (editing) {
    const frames = displayFrameRange(editing.selected_start_seconds, editing.selected_end_seconds);
    draftStatus.textContent = `Editing ${redactionNumber(editing)} · Frames ${frames}`;
    draftStatus.classList.add("active");
    clearDraftButton.disabled = false;
    setShortcutButton(clearDraftButton, "Done", "Enter", "Enter", "Done editing redaction");
    return;
  }

  draftStatus.textContent = draftStatusText();
  draftStatus.classList.toggle("active", hasDraft());
  clearDraftButton.disabled = !hasDraft();
  saveDraftButton.disabled = !isDraftReady();
  setShortcutButton(clearDraftButton, "Clear", "Esc", "Escape", "Clear draft redaction");
}

function redactionDetails(redaction, rect) {
  return [
    ["Frames", displayFrameRange(redaction.selected_start_seconds, redaction.selected_end_seconds)],
    ["Time", effectiveTimeRange(redaction, " to ")],
    ["Rect", rectLabel(rect)],
  ];
}

function draftDetails() {
  const { startSeconds, rect } = state.draft;
  const current = currentFrame().time;
  const details = [];
  if (startSeconds !== null) details.push(["Start", fmtTime(startSeconds)]);
  details.push(["Current", fmtTime(current)]);
  if (startSeconds !== null) details.push(["Frames", displayFrameRange(startSeconds, current)]);
  details.push(["Rect", rect ? rectLabel(rect) : "Not drawn"]);
  return details;
}

function detailRow([label, value]) {
  const row = document.createElement("div");
  row.className = "detail-row";
  const labelEl = document.createElement("span");
  labelEl.textContent = label;
  const valueEl = document.createElement("strong");
  valueEl.textContent = value;
  row.append(labelEl, valueEl);
  return row;
}

export function renderSelectionPanel() {
  const editing = redactionById(state.editingId);
  const selected = redactionById(state.selectedId);
  let heading;
  let details;
  if (editing) {
    heading = `Editing redaction ${redactionNumber(editing)}`;
    details = redactionDetails(editing, previewRect(editing));
  } else if (hasDraft()) {
    heading = "Draft redaction";
    details = draftDetails();
  } else if (selected) {
    heading = `Selected redaction ${redactionNumber(selected)}`;
    details = redactionDetails(selected, selected.rect);
  } else {
    const empty = document.createElement("p");
    empty.className = "empty";
    empty.textContent = "No active selection.";
    selectionPanel.replaceChildren(empty);
    return;
  }

  const title = document.createElement("div");
  title.className = "selection-title";
  title.textContent = heading;
  const list = document.createElement("div");
  list.className = "detail-list";
  list.append(...details.map(detailRow));
  selectionPanel.replaceChildren(title, list);
}
