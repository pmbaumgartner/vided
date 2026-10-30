import { HANDLE_SIZE, clamp, displayToVideo, rectHandles, videoToDisplay } from "./geometry.js";
import { currentFrame, redactionOverlaysAt, state } from "./state.js";

export const canvas = document.getElementById("frameCanvas");
const ctx = canvas.getContext("2d");

// Canvas counterparts of the CSS thumb-rect-${kind} overlay styles.
const OVERLAY_STYLES = {
  saved: { fill: "rgba(125, 184, 255, 0.22)", stroke: "rgba(125, 184, 255, 0.95)", lineWidth: 3 },
  selected: { fill: "rgba(244, 246, 248, 0.14)", stroke: "rgba(244, 246, 248, 0.98)", lineWidth: 3 },
  editing: { fill: "rgba(255, 216, 107, 0.2)", stroke: "rgba(255, 216, 107, 0.98)", lineWidth: 4, handles: true },
  draft: { fill: "rgba(255, 216, 107, 0.22)", stroke: "rgba(255, 216, 107, 0.98)", lineWidth: 3 },
};

// The frame on the canvas, which lags currentFrame() while its image loads.
let shown = null;

export function hasImage() {
  return shown !== null;
}

export function shownTime() {
  return shown.frame.time;
}

export function toDisplay(rect) {
  return videoToDisplay(rect, state.video, canvas);
}

export function toVideo(rect) {
  return displayToVideo(rect, canvas, state.video);
}

export function showFrame(frame, onShown) {
  const image = new Image();
  image.onload = () => {
    if (currentFrame() !== frame) return;
    shown = { frame, image };
    canvas.width = image.naturalWidth;
    canvas.height = image.naturalHeight;
    onShown();
  };
  image.src = `/${frame.image}`;
}

export function canvasPoint(event) {
  const box = canvas.getBoundingClientRect();
  return {
    x: clamp(((event.clientX - box.left) * canvas.width) / box.width, 0, canvas.width),
    y: clamp(((event.clientY - box.top) * canvas.height) / box.height, 0, canvas.height),
  };
}

function drawBlurPreview(rect) {
  const x = clamp(Math.floor(rect.x), 0, canvas.width - 1);
  const y = clamp(Math.floor(rect.y), 0, canvas.height - 1);
  const w = clamp(Math.ceil(rect.w), 1, canvas.width - x);
  const h = clamp(Math.ceil(rect.h), 1, canvas.height - y);
  ctx.save();
  ctx.beginPath();
  ctx.rect(x, y, w, h);
  ctx.clip();
  ctx.filter = "blur(6px)";
  ctx.drawImage(shown.image, x, y, w, h, x, y, w, h);
  ctx.restore();
}

function drawHandles(rect) {
  const half = HANDLE_SIZE / 2;
  ctx.save();
  ctx.fillStyle = "#ffd86b";
  ctx.strokeStyle = "#101218";
  ctx.lineWidth = 2;
  for (const { x, y } of rectHandles(rect)) {
    ctx.fillRect(x - half, y - half, HANDLE_SIZE, HANDLE_SIZE);
    ctx.strokeRect(x - half, y - half, HANDLE_SIZE, HANDLE_SIZE);
  }
  ctx.restore();
}

function drawOverlay(rect, kind) {
  const style = OVERLAY_STYLES[kind];
  drawBlurPreview(rect);
  ctx.save();
  ctx.fillStyle = style.fill;
  ctx.strokeStyle = style.stroke;
  ctx.lineWidth = style.lineWidth;
  ctx.fillRect(rect.x, rect.y, rect.w, rect.h);
  ctx.strokeRect(rect.x, rect.y, rect.w, rect.h);
  ctx.restore();
  if (style.handles) drawHandles(rect);
}

export function drawCanvas() {
  if (!shown) return;
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  ctx.drawImage(shown.image, 0, 0);
  for (const { rect, kind } of redactionOverlaysAt(shown.frame.time)) {
    drawOverlay(toDisplay(rect), kind);
  }
  const { gesture, draft } = state;
  if (gesture?.type === "draw") {
    drawOverlay(gesture.rect, "draft");
  } else if (draft.rect) {
    drawOverlay(toDisplay(draft.rect), "draft");
  }
}
