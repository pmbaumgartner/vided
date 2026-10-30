import { clamp } from "./geometry.js";
import { fmtTime, isFrameInDraftRange, redactionOverlaysAt, state } from "./state.js";

const filmstrip = document.getElementById("filmstrip");
const scrollLeftButton = document.getElementById("filmstripScrollLeft");
const scrollRightButton = document.getElementById("filmstripScrollRight");

// Dragging scrolls the strip; the click that ends a drag must not select a frame.
const drag = { pointerId: null, startX: 0, startScrollLeft: 0, dragging: false, suppressClickUntil: 0 };

function maxScroll() {
  return Math.max(0, filmstrip.scrollWidth - filmstrip.clientWidth);
}

function canScroll() {
  return maxScroll() > 1;
}

function updateScrollButtons() {
  const scrollable = canScroll();
  const atStart = filmstrip.scrollLeft <= 1;
  const atEnd = filmstrip.scrollLeft >= maxScroll() - 1;
  scrollLeftButton.disabled = !scrollable || atStart;
  scrollRightButton.disabled = !scrollable || atEnd;
  scrollLeftButton.classList.toggle("is-hidden", !scrollable);
  scrollRightButton.classList.toggle("is-hidden", !scrollable);
}

function scrollByPage(direction) {
  const amount = Math.max(160, filmstrip.clientWidth * 0.8);
  filmstrip.scrollBy({ left: direction * amount, behavior: "smooth" });
  window.setTimeout(updateScrollButtons, 250);
}

export function revealActiveThumb(align = "nearest") {
  const active = filmstrip.querySelector(".thumb.active");
  if (!active || !canScroll()) {
    updateScrollButtons();
    return;
  }
  active.scrollIntoView({ block: "nearest", inline: align, behavior: "smooth" });
  window.setTimeout(updateScrollButtons, 250);
}

export function renderFilmstrip() {
  if (state.frames.length === 0) {
    const empty = document.createElement("p");
    empty.className = "empty";
    empty.textContent = "No thumbnails generated yet.";
    filmstrip.replaceChildren(empty);
    return;
  }

  filmstrip.replaceChildren(
    ...state.frames.map((frame) => {
      const item = document.createElement("button");
      item.type = "button";
      item.className = "thumb";
      item.dataset.index = frame.index;
      item.title = `Frame ${frame.index + 1} at ${fmtTime(frame.time)}`;

      const imageWrap = document.createElement("div");
      imageWrap.className = "thumb-image-wrap";

      const img = document.createElement("img");
      img.loading = "lazy";
      img.src = `/${frame.image}`;
      img.alt = `Frame ${frame.index + 1}`;

      const overlayLayer = document.createElement("div");
      overlayLayer.className = "thumb-overlays";

      const label = document.createElement("span");
      label.className = "thumb-time";
      label.textContent = fmtTime(frame.time);

      imageWrap.append(img, overlayLayer);
      item.append(imageWrap, label);
      return item;
    }),
  );
  updateScrollButtons();
}

function overlayElement({ rect, kind }, index) {
  const { width, height } = state.video;
  const percent = (value, total) => `${clamp((value / total) * 100, 0, 100)}%`;
  const overlay = document.createElement("span");
  overlay.className = `thumb-rect thumb-rect-${kind}`;
  overlay.style.setProperty("--overlay-index", String(index));
  overlay.style.left = percent(rect.x, width);
  overlay.style.top = percent(rect.y, height);
  overlay.style.width = percent(rect.w, width);
  overlay.style.height = percent(rect.h, height);
  return overlay;
}

export function updateFilmstrip() {
  const draftStart = state.draft.startSeconds;
  for (const thumb of filmstrip.querySelectorAll(".thumb")) {
    const index = Number(thumb.dataset.index);
    const time = state.frames[index].time;
    const inDraft = isFrameInDraftRange(time);
    const overlays = redactionOverlaysAt(time);
    if (inDraft) overlays.push({ rect: state.draft.rect, kind: "draft" });

    thumb.classList.toggle("active", index === state.currentIndex);
    thumb.classList.toggle("draft-start", draftStart !== null && Math.abs(time - draftStart) < 0.000001);
    thumb.classList.toggle("draft-range", inDraft);
    thumb.querySelector(".thumb-overlays").replaceChildren(...overlays.map(overlayElement));
  }
}

function finishDrag(pointerId) {
  if (drag.pointerId !== pointerId) return;
  if (drag.dragging) drag.suppressClickUntil = performance.now() + 150;
  drag.pointerId = null;
  drag.dragging = false;
  filmstrip.classList.remove("is-dragging");
  updateScrollButtons();
}

export function installFilmstrip(onSelectFrame) {
  scrollLeftButton.addEventListener("click", () => scrollByPage(-1));
  scrollRightButton.addEventListener("click", () => scrollByPage(1));
  filmstrip.addEventListener("scroll", updateScrollButtons);
  window.addEventListener("resize", updateScrollButtons);

  filmstrip.addEventListener(
    "wheel",
    (event) => {
      if (!canScroll()) return;
      const delta = Math.abs(event.deltaX) > Math.abs(event.deltaY) ? event.deltaX : event.deltaY;
      if (delta === 0) return;
      const before = filmstrip.scrollLeft;
      filmstrip.scrollLeft += delta;
      if (filmstrip.scrollLeft !== before) {
        event.preventDefault();
        updateScrollButtons();
      }
    },
    { passive: false },
  );

  filmstrip.addEventListener("pointerdown", (event) => {
    if (event.button !== 0 || !canScroll()) return;
    Object.assign(drag, {
      pointerId: event.pointerId,
      startX: event.clientX,
      startScrollLeft: filmstrip.scrollLeft,
      dragging: false,
    });
  });

  window.addEventListener("pointermove", (event) => {
    if (drag.pointerId !== event.pointerId) return;
    const deltaX = event.clientX - drag.startX;
    if (!drag.dragging && Math.abs(deltaX) < 6) return;
    drag.dragging = true;
    filmstrip.classList.add("is-dragging");
    filmstrip.scrollLeft = drag.startScrollLeft - deltaX;
    event.preventDefault();
    updateScrollButtons();
  });

  window.addEventListener("pointerup", (event) => finishDrag(event.pointerId));
  window.addEventListener("pointercancel", (event) => finishDrag(event.pointerId));

  filmstrip.addEventListener("click", (event) => {
    if (performance.now() <= drag.suppressClickUntil) {
      drag.suppressClickUntil = 0;
      return;
    }
    const thumb = event.target.closest(".thumb");
    if (thumb) onSelectFrame(Number(thumb.dataset.index));
  });
}
