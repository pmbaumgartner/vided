// Pure rectangle math. Display rects are canvas pixels; video rects are
// integer pixels of the output video.

export const HANDLE_SIZE = 10;
export const MIN_RECT_SIZE = 8;

export function clamp(value, low, high) {
  return Math.max(low, Math.min(high, value));
}

export function normalizeRect(a, b) {
  return {
    x: Math.min(a.x, b.x),
    y: Math.min(a.y, b.y),
    w: Math.abs(a.x - b.x),
    h: Math.abs(a.y - b.y),
  };
}

export function pointInRect(point, rect) {
  return point.x >= rect.x && point.x <= rect.x + rect.w && point.y >= rect.y && point.y <= rect.y + rect.h;
}

export function rectsEqual(a, b) {
  return a.x === b.x && a.y === b.y && a.w === b.w && a.h === b.h;
}

export function displayToVideo(rect, display, video) {
  const sx = video.width / display.width;
  const sy = video.height / display.height;
  const x = clamp(Math.round(rect.x * sx), 0, video.width - 1);
  const y = clamp(Math.round(rect.y * sy), 0, video.height - 1);
  return {
    x,
    y,
    w: clamp(Math.round(rect.w * sx), 1, video.width - x),
    h: clamp(Math.round(rect.h * sy), 1, video.height - y),
  };
}

export function videoToDisplay(rect, video, display) {
  const sx = display.width / video.width;
  const sy = display.height / video.height;
  return { x: rect.x * sx, y: rect.y * sy, w: rect.w * sx, h: rect.h * sy };
}

export function rectHandles(rect) {
  const left = rect.x;
  const centerX = rect.x + rect.w / 2;
  const right = rect.x + rect.w;
  const top = rect.y;
  const centerY = rect.y + rect.h / 2;
  const bottom = rect.y + rect.h;
  return [
    { name: "nw", x: left, y: top, cursor: "nwse-resize" },
    { name: "n", x: centerX, y: top, cursor: "ns-resize" },
    { name: "ne", x: right, y: top, cursor: "nesw-resize" },
    { name: "e", x: right, y: centerY, cursor: "ew-resize" },
    { name: "se", x: right, y: bottom, cursor: "nwse-resize" },
    { name: "s", x: centerX, y: bottom, cursor: "ns-resize" },
    { name: "sw", x: left, y: bottom, cursor: "nesw-resize" },
    { name: "w", x: left, y: centerY, cursor: "ew-resize" },
  ];
}

export function handleAt(point, rect) {
  const half = HANDLE_SIZE / 2;
  return rectHandles(rect).find(
    (handle) => Math.abs(point.x - handle.x) <= half && Math.abs(point.y - handle.y) <= half,
  );
}

export function moveRect(rect, dx, dy, bounds) {
  return {
    x: clamp(rect.x + dx, 0, Math.max(0, bounds.width - rect.w)),
    y: clamp(rect.y + dy, 0, Math.max(0, bounds.height - rect.h)),
    w: rect.w,
    h: rect.h,
  };
}

export function resizeRect(rect, handle, dx, dy, bounds) {
  let left = rect.x;
  let top = rect.y;
  let right = rect.x + rect.w;
  let bottom = rect.y + rect.h;
  if (handle.includes("w")) left = clamp(left + dx, 0, right - MIN_RECT_SIZE);
  if (handle.includes("e")) right = clamp(right + dx, left + MIN_RECT_SIZE, bounds.width);
  if (handle.includes("n")) top = clamp(top + dy, 0, bottom - MIN_RECT_SIZE);
  if (handle.includes("s")) bottom = clamp(bottom + dy, top + MIN_RECT_SIZE, bounds.height);
  return { x: left, y: top, w: right - left, h: bottom - top };
}
