import { canvas, canvasPoint, drawCanvas, hasImage, shownTime, toDisplay, toVideo } from "./canvas.js";
import { handleAt, moveRect, normalizeRect, pointInRect, rectsEqual, resizeRect } from "./geometry.js";
import { isVisibleAt, redactionById, state, visibleRedactionsAt } from "./state.js";

// Drags smaller than this (in canvas pixels) leave no draft rectangle.
const DRAW_THRESHOLD = 2;

// state.gesture is one of:
//   { type: "draw", start, rect }                         rect: display pixels
//   { type: "move" | "resize", id, handle, start, startRect, preview }
//                                       startRect: display pixels; preview: video pixels
let actions = null;

// Handles of the redaction being edited resize it; its body moves it.
function editTargetAt(point) {
  const redaction = redactionById(state.editingId);
  if (!redaction || !isVisibleAt(redaction, shownTime())) return null;
  const rect = toDisplay(redaction.rect);
  const handle = handleAt(point, rect);
  if (handle) return { redaction, rect, type: "resize", handle: handle.name, cursor: handle.cursor };
  if (pointInRect(point, rect)) return { redaction, rect, type: "move", handle: null, cursor: "move" };
  return null;
}

function redactionAt(point) {
  return visibleRedactionsAt(shownTime()).findLast((redaction) => pointInRect(point, toDisplay(redaction.rect)));
}

// Without a hover point (after any refresh or on leaving the canvas) the cursor resets.
export function updateCursor(point = null) {
  canvas.style.cursor = (point && editTargetAt(point)?.cursor) || "";
}

function startGesture(event) {
  if (!hasImage()) return;
  const point = canvasPoint(event);
  const target = editTargetAt(point);
  if (target) {
    state.gesture = {
      type: target.type,
      id: target.redaction.id,
      handle: target.handle,
      start: point,
      startRect: target.rect,
      preview: { ...target.redaction.rect },
    };
    actions.refresh();
    return;
  }
  if (state.editingId) return;

  const hit = redactionAt(point);
  if (hit) {
    actions.selectRedaction(hit.id, { scrollRow: true });
    return;
  }
  actions.setSelection(null);
  state.draft.rect = null;
  state.gesture = { type: "draw", start: point, rect: { x: point.x, y: point.y, w: 1, h: 1 } };
  actions.refresh();
}

function updateGesture(point) {
  const gesture = state.gesture;
  if (gesture.type === "draw") {
    gesture.rect = normalizeRect(gesture.start, point);
    drawCanvas();
    return;
  }
  const dx = point.x - gesture.start.x;
  const dy = point.y - gesture.start.y;
  const rect =
    gesture.type === "move"
      ? moveRect(gesture.startRect, dx, dy, canvas)
      : resizeRect(gesture.startRect, gesture.handle, dx, dy, canvas);
  gesture.preview = toVideo(rect);
  actions.refresh();
}

// Only mouseup and Enter complete a gesture. It is consumed before persisting
// so a later completion event cannot commit it again.
export function completeGesture() {
  const gesture = state.gesture;
  if (!gesture) return;
  state.gesture = null;
  if (gesture.type === "draw") {
    if (gesture.rect.w > DRAW_THRESHOLD && gesture.rect.h > DRAW_THRESHOLD) {
      state.draft.rect = toVideo(gesture.rect);
    }
    actions.refresh();
    return;
  }
  const redaction = redactionById(gesture.id);
  if (rectsEqual(gesture.preview, redaction.rect)) {
    actions.refresh();
    return;
  }
  redaction.rect = gesture.preview;
  actions.commit();
}

// `appActions` provides refresh, commit, selectRedaction, and setSelection.
export function installGestures(appActions) {
  actions = appActions;
  canvas.addEventListener("mousedown", startGesture);
  canvas.addEventListener("mousemove", (event) => {
    if (!hasImage()) return;
    const point = canvasPoint(event);
    if (state.gesture) {
      updateGesture(point);
    } else {
      updateCursor(point);
    }
  });
  canvas.addEventListener("mouseleave", () => updateCursor());
  window.addEventListener("mouseup", completeGesture);
}
