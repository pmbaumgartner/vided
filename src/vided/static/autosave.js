const statusLabel = document.getElementById("saveState");
const retryButton = document.getElementById("saveButton");

const LABELS = {
  saved: "Saved",
  dirty: "Unsaved changes",
  saving: "Autosaving...",
  error: "Autosave failed",
};

// Saves after every change with at most one request in flight. Changes made
// during a request trigger one follow-up save of the then-current document;
// only the response for the current version reaches `onSaved`.
export function createAutosave({ save, onSaved }) {
  let version = 0;
  let savedVersion = 0;
  let inFlight = false;
  let error = null;

  function status() {
    if (inFlight) return "saving";
    if (error) return "error";
    return version === savedVersion ? "saved" : "dirty";
  }

  function render() {
    const current = status();
    statusLabel.textContent = LABELS[current];
    statusLabel.className = `save-state ${current}`;
    statusLabel.title = current === "error" ? error.message : "";
    retryButton.hidden = current !== "error";
    retryButton.disabled = current !== "error";
  }

  async function flush() {
    if (inFlight || version === savedVersion) return;
    const sending = version;
    inFlight = true;
    render();
    let payload = null;
    try {
      payload = await save();
      savedVersion = sending;
      error = null;
    } catch (caught) {
      error = caught;
    }
    inFlight = false;
    render();
    if (error) return;
    if (sending === version) {
      onSaved(payload);
    } else {
      flush();
    }
  }

  retryButton.addEventListener("click", flush);
  window.addEventListener("beforeunload", (event) => {
    if (!inFlight && version === savedVersion) return;
    event.preventDefault();
    event.returnValue = "";
  });
  render();

  return {
    change() {
      version += 1;
      error = null;
      flush();
    },
  };
}
