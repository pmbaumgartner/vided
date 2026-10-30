import { redactionById, state } from "./state.js";

const BLUR_PRESETS = {
  low: 10,
  medium: 18,
  high: 30,
};

const bufferInputs = {
  buffer_pre_seconds: document.getElementById("bufferPreInput"),
  buffer_post_seconds: document.getElementById("bufferPostInput"),
};
const blurOptions = Array.from(document.querySelectorAll(".blur-option"));

// Strength for new redactions only; existing redactions keep their style.
let blurLevel = "medium";

function blurLevelForRadius(radius = BLUR_PRESETS.medium) {
  if (radius <= (BLUR_PRESETS.low + BLUR_PRESETS.medium) / 2) return "low";
  if (radius >= (BLUR_PRESETS.medium + BLUR_PRESETS.high) / 2) return "high";
  return "medium";
}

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
    buffer_pre_seconds: Number(bufferInputs.buffer_pre_seconds.value),
    buffer_post_seconds: Number(bufferInputs.buffer_post_seconds.value),
  };
}

export function blurStyle() {
  return { type: "blur", filter: "boxblur", luma_radius: BLUR_PRESETS[blurLevel], luma_power: 3 };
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
  setBlurLevel(blurLevelForRadius(state.document.defaults?.style?.luma_radius));
  showBuffers(null);
}
