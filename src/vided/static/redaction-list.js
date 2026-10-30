import { displayFrameRange, effectiveTimeRange, redactions, state } from "./state.js";

const list = document.getElementById("redactionList");

// Icons use path data from Lucide, ISC licensed: https://lucide.dev/license
const ICON_PATHS = {
  jump: '<circle cx="12" cy="12" r="10"></circle><path d="M8 12h8"></path><path d="m12 16 4-4-4-4"></path>',
  edit: '<path d="M21.174 6.812a1 1 0 0 0-3.986-3.987L3.842 16.174a2 2 0 0 0-.5.83l-1.321 4.352a.5.5 0 0 0 .623.622l4.353-1.32a2 2 0 0 0 .83-.497z"></path><path d="m15 5 4 4"></path>',
  frame: '<rect width="18" height="18" x="3" y="3" rx="2" ry="2"></rect><path d="M7 3v18"></path>',
  trash:
    '<path d="M3 6h18"></path><path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"></path><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"></path><path d="M10 11v6"></path><path d="M14 11v6"></path>',
};

function iconSvg(name) {
  return `<svg aria-hidden="true" viewBox="0 0 24 24">${ICON_PATHS[name]}</svg>`;
}

function iconButton(icon, label, action, className = "") {
  const button = document.createElement("button");
  button.type = "button";
  button.className = ["icon-button", className].filter(Boolean).join(" ");
  button.dataset.action = action;
  button.innerHTML = iconSvg(icon);
  button.setAttribute("aria-label", label);
  button.title = label;
  return button;
}

// `handlers` maps each row action (select, edit, jump, delete) to a function of the redaction id.
export function installRedactionList(handlers) {
  list.addEventListener("click", (event) => {
    const row = event.target.closest(".redaction-row");
    if (!row) return;
    const action = event.target.closest("button")?.dataset.action ?? "select";
    handlers[action](row.dataset.redactionId);
  });
}

function redactionRow(redaction, index) {
  const timing = state.resolved.get(redaction.id);
  const timeRange = effectiveTimeRange(redaction);
  const selectedFrames = displayFrameRange(redaction.selected_start_seconds, redaction.selected_end_seconds);
  const effectiveFrames = timing
    ? displayFrameRange(timing.effective_start_seconds, timing.effective_end_seconds)
    : "pending";
  const r = redaction.rect;
  const geometry = `x ${r.x}, y ${r.y}, ${r.w}×${r.h}`;

  const row = document.createElement("div");
  row.className = "redaction-row";
  row.dataset.redactionId = redaction.id;
  row.title = `${selectedFrames} selected · ${effectiveFrames} effective · ${timeRange} · ${geometry}`;
  row.setAttribute("aria-label", `Redaction ${index + 1}: ${selectedFrames} selected, ${timeRange}, ${geometry}`);

  const title = document.createElement("strong");
  title.className = "redaction-index";
  title.textContent = String(index + 1);

  const frames = document.createElement("span");
  frames.className = "redaction-frames";
  frames.innerHTML = iconSvg("frame");
  frames.append(document.createTextNode(selectedFrames));

  const time = document.createElement("span");
  time.className = "redaction-time";
  time.textContent = timeRange;

  const actions = document.createElement("div");
  actions.className = "redaction-row-actions";
  actions.append(
    iconButton("edit", "Edit redaction", "edit", "redaction-edit-button"),
    iconButton("jump", "Jump to redaction", "jump"),
    iconButton("trash", "Delete redaction", "delete", "danger"),
  );

  const content = document.createElement("div");
  content.className = "redaction-row-content";
  content.append(title, frames, time, actions);
  row.append(content);
  return row;
}

export function renderRedactionList() {
  const items = redactions();
  if (items.length === 0) {
    const empty = document.createElement("p");
    empty.className = "empty";
    empty.textContent = "No redactions yet.";
    list.replaceChildren(empty);
    return;
  }
  list.replaceChildren(...items.map(redactionRow));
}

export function updateRedactionList() {
  for (const row of list.querySelectorAll(".redaction-row")) {
    row.classList.toggle("selected", row.dataset.redactionId === state.selectedId);
    row.querySelector(".redaction-edit-button").classList.toggle("active", row.dataset.redactionId === state.editingId);
  }
}

export function revealSelectedRow() {
  const row = Array.from(list.querySelectorAll(".redaction-row")).find(
    (candidate) => candidate.dataset.redactionId === state.selectedId,
  );
  row?.scrollIntoView({ block: "nearest", behavior: "smooth" });
}
