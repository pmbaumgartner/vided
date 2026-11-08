import { redactionById, state } from "./state.js";

const bufferInputs = {
  buffer_pre: document.getElementById("bufferPreInput"),
  buffer_post: document.getElementById("bufferPostInput"),
};
const blurOptions = Array.from(document.querySelectorAll(".blur-option"));

// Strength (low, medium or high) for new redactions only; existing redactions keep
// their style. The server owns what each strength means.
let blurLevel = "medium";

function setBlurLevel(level) {
  blurLevel = level;
  for (const button of blurOptions) {
    button.classList.toggle("active", button.dataset.blurLevel === level);
    button.setAttribute("aria-pressed", String(button.dataset.blurLevel === level));
  }
}

// Shows a redaction's buffers, or the document defaults when none is selected.
export function showBuffers(redaction) {
  for (const [field, input] of Object.entries(bufferInputs)) {
    input.value = redaction?.[field] ?? state.document.defaults?.[field] ?? 0;
  }
}

export function bufferValues() {
  return {
    buffer_pre: Number(bufferInputs.buffer_pre.value),
    buffer_post: Number(bufferInputs.buffer_post.value),
  };
}

export function blurStyle() {
  return { type: "blur", strength: blurLevel };
}

// Buffer edits apply to the selected redaction; `onChange` persists them.
export function installSettings(onChange) {
  for (const [field, input] of Object.entries(bufferInputs)) {
    input.addEventListener("change", () => {
      const redaction = redactionById(state.selectedId);
      if (!redaction || !input.reportValidity()) return;
      redaction[field] = Number(input.value);
      state.resolved.delete(redaction.id); // Effective timing is stale until the save resolves it.
      onChange();
    });
  }
  for (const button of blurOptions) {
    button.addEventListener("click", () => setBlurLevel(button.dataset.blurLevel));
  }
  setBlurLevel(state.document.defaults?.style?.strength ?? "medium");
  showBuffers(null);
}
