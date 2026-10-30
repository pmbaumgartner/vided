import { state } from "./state.js";

function isTextEntry(target) {
  return (
    target instanceof HTMLInputElement || target instanceof HTMLSelectElement || target instanceof HTMLTextAreaElement
  );
}

export function installKeyboard({ selectFrame, setDraftStart, submit, cancel }) {
  const shortcuts = {
    ArrowLeft: () => selectFrame(state.currentIndex - 1),
    ArrowRight: () => selectFrame(state.currentIndex + 1),
    Home: () => selectFrame(0, { scrollAlign: "center" }),
    End: () => selectFrame(state.frames.length - 1, { scrollAlign: "center" }),
    s: setDraftStart,
    Enter: submit,
    Escape: cancel,
  };
  window.addEventListener("keydown", (event) => {
    if (isTextEntry(event.target)) return;
    const shortcut = shortcuts[event.key === "S" ? "s" : event.key];
    if (!shortcut) return;
    event.preventDefault();
    shortcut();
  });
}
