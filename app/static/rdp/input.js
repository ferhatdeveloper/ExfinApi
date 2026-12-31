const SCANCODE_MAP = {
  Escape: 0x01, Digit1: 0x02, Digit2: 0x03, Digit3: 0x04,
  Digit4: 0x05, Digit5: 0x06, Digit6: 0x07, Digit7: 0x08,
  Digit8: 0x09, Digit9: 0x0A, Digit0: 0x0B, Minus: 0x0C,
  Equal: 0x0D, Backspace: 0x0E, Tab: 0x0F,
  KeyQ: 0x10, KeyW: 0x11, KeyE: 0x12, KeyR: 0x13,
  KeyT: 0x14, KeyY: 0x15, KeyU: 0x16, KeyI: 0x17,
  KeyO: 0x18, KeyP: 0x19, BracketLeft: 0x1A, BracketRight: 0x1B,
  Enter: 0x1C, ControlLeft: 0x1D,
  KeyA: 0x1E, KeyS: 0x1F, KeyD: 0x20, KeyF: 0x21,
  KeyG: 0x22, KeyH: 0x23, KeyJ: 0x24, KeyK: 0x25,
  KeyL: 0x26, Semicolon: 0x27, Quote: 0x28, Backquote: 0x29,
  ShiftLeft: 0x2A, Backslash: 0x2B,
  KeyZ: 0x2C, KeyX: 0x2D, KeyC: 0x2E, KeyV: 0x2F,
  KeyB: 0x30, KeyN: 0x31, KeyM: 0x32, Comma: 0x33,
  Period: 0x34, Slash: 0x35, ShiftRight: 0x36,
  NumpadMultiply: 0x37, AltLeft: 0x38, Space: 0x39,
  CapsLock: 0x3A,
  F1: 0x3B, F2: 0x3C, F3: 0x3D, F4: 0x3E,
  F5: 0x3F, F6: 0x40, F7: 0x41, F8: 0x42,
  F9: 0x43, F10: 0x44,
  NumLock: 0x45, ScrollLock: 0x46,
  Numpad7: 0x47, Numpad8: 0x48, Numpad9: 0x49,
  NumpadSubtract: 0x4A, Numpad4: 0x4B, Numpad5: 0x4C,
  Numpad6: 0x4D, NumpadAdd: 0x4E, Numpad1: 0x4F,
  Numpad2: 0x50, Numpad3: 0x51, Numpad0: 0x52,
  NumpadDecimal: 0x53, IntlBackslash: 0x56,
  F11: 0x57, F12: 0x58,
  NumpadEnter: 0xE01C, ControlRight: 0xE01D,
  NumpadDivide: 0xE035, PrintScreen: 0xE037,
  AltRight: 0xE038, Home: 0xE047, ArrowUp: 0xE048,
  PageUp: 0xE049, ArrowLeft: 0xE04B, ArrowRight: 0xE04D,
  End: 0xE04F, ArrowDown: 0xE050, PageDown: 0xE051,
  Insert: 0xE052, Delete: 0xE053,
  MetaLeft: 0xE05B, MetaRight: 0xE05C, ContextMenu: 0xE05D,
  Pause: 0xE11D45,
};

const KEY_NAME_MAP = {
  Escape: 'Escape', Esc: 'Escape',
  Enter: 'Enter', Tab: 'Tab', Backspace: 'Backspace',
  ' ': 'Space', Spacebar: 'Space',
  ArrowUp: 'ArrowUp', ArrowDown: 'ArrowDown',
  ArrowLeft: 'ArrowLeft', ArrowRight: 'ArrowRight',
  Delete: 'Delete', Del: 'Delete',
  Home: 'Home', End: 'End', PageUp: 'PageUp', PageDown: 'PageDown',
  Insert: 'Insert',
  Control: 'ControlLeft', Alt: 'AltLeft', Shift: 'ShiftLeft', Meta: 'MetaLeft',
};

const TAP_SLOP_PX = 12;
const TWO_FINGER_SLOP_PX = 22;
const TWO_FINGER_TAP_MS = 480;
const LONG_PRESS_MS = 560;
const SECOND_FINGER_WAIT_MS = 55;
const MOUSE_AFTER_TOUCH_MS = 700;

let activeSession = null;
let activeCanvas = null;
let DeviceEventRef = null;
let InputTransactionRef = null;
let mouseMode = false;
let cursorX = 8;
let cursorY = 8;
let handlersBound = false;
let ignoreMouseUntil = 0;
const heldScancodes = new Set();
const heldKeys = new Set();
const MODIFIER_KEYS = new Set(['ControlLeft', 'AltLeft', 'MetaLeft', 'ShiftLeft']);

const touch = {
  ids: new Map(),
  startedAt: 0,
  moved: false,
  twoFinger: false,
  twoFingerMoved: false,
  twoFingerStartedAt: 0,
  leftDown: false,
  longPressTimer: 0,
  pressTimer: 0,
  pinchStartY: 0,
  lastX: 0,
  lastY: 0,
};

function apply(events) {
  if (!activeSession || !InputTransactionRef) return;
  const tx = new InputTransactionRef();
  for (const event of events) tx.addEvent(event);
  activeSession.applyInputs(tx);
}

function canvasPoint(clientX, clientY) {
  const rect = activeCanvas.getBoundingClientRect();
  const scaleX = activeCanvas.width / Math.max(rect.width, 1);
  const scaleY = activeCanvas.height / Math.max(rect.height, 1);
  return {
    x: Math.round((clientX - rect.left) * scaleX),
    y: Math.round((clientY - rect.top) * scaleY),
    scaleX,
    scaleY,
    rect,
  };
}

function clamp(value, min, max) {
  return Math.min(max, Math.max(min, value));
}

function updateCursorOverlay() {
  const overlay = document.getElementById('localCursor');
  if (!overlay || !activeCanvas) return;
  if (!mouseMode) {
    overlay.hidden = true;
    return;
  }
  const rect = activeCanvas.getBoundingClientRect();
  const x = rect.left + (cursorX / Math.max(activeCanvas.width, 1)) * rect.width;
  const y = rect.top + (cursorY / Math.max(activeCanvas.height, 1)) * rect.height;
  overlay.hidden = false;
  overlay.style.transform = `translate(${x}px, ${y}px)`;
}

function moveTo(x, y) {
  if (!activeCanvas || !DeviceEventRef) return;
  cursorX = clamp(x, 0, Math.max(activeCanvas.width - 1, 0));
  cursorY = clamp(y, 0, Math.max(activeCanvas.height - 1, 0));
  apply([DeviceEventRef.mouseMove(cursorX, cursorY)]);
  updateCursorOverlay();
}

function clickButton(button) {
  if (!DeviceEventRef) return;
  apply([
    DeviceEventRef.mouseMove(cursorX, cursorY),
    DeviceEventRef.mouseButtonPressed(button),
    DeviceEventRef.mouseButtonReleased(button),
  ]);
}

function pressButton(button) {
  if (!DeviceEventRef) return;
  apply([DeviceEventRef.mouseButtonPressed(button)]);
}

function releaseButton(button) {
  if (!DeviceEventRef) return;
  apply([DeviceEventRef.mouseButtonReleased(button)]);
}

function clearTimer(name) {
  if (touch[name]) {
    clearTimeout(touch[name]);
    touch[name] = 0;
  }
}

function resetTouchGesture() {
  clearTimer('longPressTimer');
  clearTimer('pressTimer');
  if (touch.leftDown) {
    releaseButton(0);
    touch.leftDown = false;
  }
  touch.ids.clear();
  touch.moved = false;
  touch.twoFinger = false;
  touch.twoFingerMoved = false;
  touch.startedAt = 0;
  touch.twoFingerStartedAt = 0;
}

function sessionWantsKeyboard() {
  if (!activeSession || !activeCanvas) return false;
  if (document.body && document.body.classList.contains('auth')) return false;
  return true;
}

function isTypingTarget(target) {
  if (!target || target === activeCanvas) return false;
  const tag = String(target.tagName || '').toUpperCase();
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return true;
  return !!target.isContentEditable;
}

export function focusRdpCanvas() {
  if (!activeCanvas) return false;
  if (activeCanvas.tabIndex < 0) activeCanvas.tabIndex = 0;
  try {
    activeCanvas.focus({ preventScroll: true });
  } catch (_) {
    activeCanvas.focus();
  }
  return document.activeElement === activeCanvas;
}

function scancodeFromEvent(event) {
  if (event.code && SCANCODE_MAP[event.code] != null) return SCANCODE_MAP[event.code];
  const named = KEY_NAME_MAP[event.key];
  if (named && SCANCODE_MAP[named] != null) return SCANCODE_MAP[named];
  if (event.key && event.key.length === 1) {
    const upper = event.key.toUpperCase();
    if (upper >= 'A' && upper <= 'Z' && SCANCODE_MAP[`Key${upper}`] != null) {
      return SCANCODE_MAP[`Key${upper}`];
    }
    if (upper >= '0' && upper <= '9' && SCANCODE_MAP[`Digit${upper}`] != null) {
      return SCANCODE_MAP[`Digit${upper}`];
    }
  }
  return null;
}

function sendUnicodeChar(char) {
  if (!DeviceEventRef || !char) return;
  apply([
    DeviceEventRef.unicodePressed(char),
    DeviceEventRef.unicodeReleased(char),
  ]);
}

function handleKeyEvent(event, pressed) {
  if (!sessionWantsKeyboard()) return;
  if (isTypingTarget(event.target)) return;
  if (event.isComposing || event.key === 'Process') return;
  event.preventDefault();
  event.stopPropagation();
  if (pressed) focusRdpCanvas();

  const scancode = scancodeFromEvent(event);
  if (scancode != null) {
    if (pressed) {
      apply([DeviceEventRef.keyPressed(scancode)]);
      heldScancodes.add(scancode);
    } else {
      apply([DeviceEventRef.keyReleased(scancode)]);
      heldScancodes.delete(scancode);
    }
    return;
  }

  if (
    pressed
    && event.key
    && event.key.length === 1
    && !event.ctrlKey
    && !event.metaKey
    && !event.altKey
  ) {
    sendUnicodeChar(event.key);
  }
}

function releaseHeldKeys() {
  if (!DeviceEventRef || heldScancodes.size === 0) {
    heldScancodes.clear();
    return;
  }
  const events = [];
  for (const scancode of heldScancodes) {
    events.push(DeviceEventRef.keyReleased(scancode));
  }
  heldScancodes.clear();
  apply(events);
}

function pressLeftAt(clientX, clientY) {
  const point = canvasPoint(clientX, clientY);
  moveTo(point.x, point.y);
  if (!touch.leftDown && !mouseMode) {
    pressButton(0);
    touch.leftDown = true;
  }
}

function beginTwoFinger(event) {
  clearTimer('longPressTimer');
  clearTimer('pressTimer');
  if (touch.leftDown) {
    releaseButton(0);
    touch.leftDown = false;
  }
  touch.twoFinger = true;
  touch.twoFingerMoved = false;
  touch.twoFingerStartedAt = Date.now();
  touch.moved = true;
  if (event.touches.length >= 2) {
    touch.pinchStartY = (event.touches[0].clientY + event.touches[1].clientY) / 2;
    const midX = (event.touches[0].clientX + event.touches[1].clientX) / 2;
    const midY = touch.pinchStartY;
    const point = canvasPoint(midX, midY);
    moveTo(point.x, point.y);
  }
}

function finishTouchGesture() {
  clearTimer('longPressTimer');
  clearTimer('pressTimer');
  const elapsed = Date.now() - (touch.twoFinger ? touch.twoFingerStartedAt : touch.startedAt);
  if (touch.twoFinger) {
    if (!touch.twoFingerMoved && elapsed <= TWO_FINGER_TAP_MS) {
      clickButton(2);
    }
    resetTouchGesture();
    return;
  }
  if (mouseMode) {
    if (!touch.moved && elapsed < 320) clickButton(0);
    resetTouchGesture();
    return;
  }
  if (touch.leftDown) {
    releaseButton(0);
    touch.leftDown = false;
  } else if (!touch.moved && elapsed < 500) {
    clickButton(0);
  }
  resetTouchGesture();
}

function onTouchStart(event) {
  event.preventDefault();
  ignoreMouseUntil = Date.now() + MOUSE_AFTER_TOUCH_MS;
  focusRdpCanvas();
  for (const item of event.changedTouches) {
    touch.ids.set(item.identifier, { x: item.clientX, y: item.clientY, startX: item.clientX, startY: item.clientY });
  }
  if (event.touches.length >= 2) {
    beginTwoFinger(event);
    return;
  }
  const pointTouch = event.changedTouches[0];
  if (!pointTouch) return;
  touch.startedAt = Date.now();
  touch.moved = false;
  touch.twoFinger = false;
  touch.lastX = pointTouch.clientX;
  touch.lastY = pointTouch.clientY;
  const point = canvasPoint(pointTouch.clientX, pointTouch.clientY);
  moveTo(point.x, point.y);
  clearTimer('pressTimer');
  clearTimer('longPressTimer');
  touch.pressTimer = setTimeout(() => {
    touch.pressTimer = 0;
    if (touch.twoFinger || touch.ids.size !== 1) return;
    pressLeftAt(touch.lastX, touch.lastY);
  }, SECOND_FINGER_WAIT_MS);
  touch.longPressTimer = setTimeout(() => {
    touch.longPressTimer = 0;
    if (touch.moved || touch.twoFinger || touch.ids.size !== 1) return;
    if (touch.leftDown) {
      releaseButton(0);
      touch.leftDown = false;
    }
    clickButton(2);
  }, LONG_PRESS_MS);
}

function onTouchMove(event) {
  event.preventDefault();
  ignoreMouseUntil = Date.now() + MOUSE_AFTER_TOUCH_MS;
  if (event.touches.length >= 2 || touch.twoFinger) {
    if (!touch.twoFinger) beginTwoFinger(event);
    const y = event.touches.length >= 2
      ? (event.touches[0].clientY + event.touches[1].clientY) / 2
      : touch.pinchStartY;
    const delta = y - touch.pinchStartY;
    if (Math.abs(delta) > TWO_FINGER_SLOP_PX) {
      touch.twoFingerMoved = true;
      apply([DeviceEventRef.wheelRotations(true, delta > 0 ? 1 : -1, 1)]);
      touch.pinchStartY = y;
    }
    return;
  }
  const item = event.changedTouches[0];
  if (!item) return;
  const dx = item.clientX - touch.lastX;
  const dy = item.clientY - touch.lastY;
  if (Math.hypot(item.clientX - (touch.ids.get(item.identifier)?.startX ?? item.clientX), item.clientY - (touch.ids.get(item.identifier)?.startY ?? item.clientY)) > TAP_SLOP_PX) {
    touch.moved = true;
    clearTimer('longPressTimer');
  }
  if (touch.moved && !touch.leftDown && !mouseMode && !touch.twoFinger) {
    clearTimer('pressTimer');
    pressLeftAt(item.clientX, item.clientY);
  }
  if (mouseMode) {
    const point = canvasPoint(item.clientX, item.clientY);
    moveTo(cursorX + Math.round(dx * point.scaleX * 1.35), cursorY + Math.round(dy * point.scaleY * 1.35));
  } else {
    const point = canvasPoint(item.clientX, item.clientY);
    moveTo(point.x, point.y);
  }
  touch.lastX = item.clientX;
  touch.lastY = item.clientY;
  const stored = touch.ids.get(item.identifier);
  if (stored) {
    stored.x = item.clientX;
    stored.y = item.clientY;
  }
}

function onTouchEnd(event) {
  event.preventDefault();
  ignoreMouseUntil = Date.now() + MOUSE_AFTER_TOUCH_MS;
  for (const item of event.changedTouches) touch.ids.delete(item.identifier);
  if (event.touches.length > 0) return;
  finishTouchGesture();
}

function onTouchCancel(event) {
  event.preventDefault();
  ignoreMouseUntil = Date.now() + MOUSE_AFTER_TOUCH_MS;
  resetTouchGesture();
}

export function setMouseMode(enabled) {
  mouseMode = !!enabled;
  document.body.classList.toggle('mouse-mode', mouseMode);
  updateCursorOverlay();
  return mouseMode;
}

export function isMouseMode() {
  return mouseMode;
}

export function sendUnicodeText(text) {
  if (!activeSession || !DeviceEventRef || !text) return false;
  for (const char of text) {
    apply([
      DeviceEventRef.unicodePressed(char),
      DeviceEventRef.unicodeReleased(char),
    ]);
  }
  return true;
}

export function sendNamedKey(code) {
  const scancode = SCANCODE_MAP[code];
  if (scancode == null || !DeviceEventRef) return false;
  if (MODIFIER_KEYS.has(code)) {
    if (heldKeys.has(code)) {
      apply([DeviceEventRef.keyReleased(scancode)]);
      heldKeys.delete(code);
    } else {
      apply([DeviceEventRef.keyPressed(scancode)]);
      heldKeys.add(code);
    }
    return true;
  }
  apply([
    DeviceEventRef.keyPressed(scancode),
    DeviceEventRef.keyReleased(scancode),
  ]);
  return true;
}

export function sendRightClick() {
  clickButton(2);
  return true;
}

export function setupInputHandlers(canvas, session, { DeviceEvent, InputTransaction }) {
  activeCanvas = canvas;
  activeSession = session;
  DeviceEventRef = DeviceEvent;
  InputTransactionRef = InputTransaction;
  cursorX = Math.round(canvas.width / 2);
  cursorY = Math.round(canvas.height / 2);
  moveTo(cursorX, cursorY);
  canvas.tabIndex = 0;
  canvas.style.touchAction = 'none';
  focusRdpCanvas();

  if (handlersBound) return;
  handlersBound = true;

  const mouseBlocked = () => Date.now() < ignoreMouseUntil || mouseMode;

  canvas.addEventListener('mousemove', (e) => {
    if (mouseBlocked()) return;
    const point = canvasPoint(e.clientX, e.clientY);
    moveTo(point.x, point.y);
  });
  canvas.addEventListener('mousedown', (e) => {
    e.preventDefault();
    focusRdpCanvas();
    if (mouseBlocked()) return;
    const point = canvasPoint(e.clientX, e.clientY);
    moveTo(point.x, point.y);
    apply([DeviceEvent.mouseButtonPressed(e.button)]);
  });
  canvas.addEventListener('mouseup', (e) => {
    e.preventDefault();
    if (mouseBlocked()) return;
    apply([DeviceEvent.mouseButtonReleased(e.button)]);
  });
  canvas.addEventListener('wheel', (e) => {
    e.preventDefault();
    if (e.deltaY !== 0) {
      apply([DeviceEvent.wheelRotations(true, e.deltaY > 0 ? -1 : 1, 1)]);
    }
  }, { passive: false });
  canvas.addEventListener('contextmenu', (e) => e.preventDefault());

  canvas.addEventListener('touchstart', onTouchStart, { passive: false });
  canvas.addEventListener('touchmove', onTouchMove, { passive: false });
  canvas.addEventListener('touchend', onTouchEnd, { passive: false });
  canvas.addEventListener('touchcancel', onTouchCancel, { passive: false });

  window.addEventListener('keydown', (e) => handleKeyEvent(e, true), true);
  window.addEventListener('keyup', (e) => handleKeyEvent(e, false), true);
  window.addEventListener('blur', releaseHeldKeys);
  window.addEventListener('focus', () => {
    if (sessionWantsKeyboard()) focusRdpCanvas();
  });
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) releaseHeldKeys();
    else if (sessionWantsKeyboard()) focusRdpCanvas();
  });
  document.addEventListener('pointerdown', (e) => {
    if (!sessionWantsKeyboard()) return;
    if (isTypingTarget(e.target)) return;
    if (e.target && e.target.closest && e.target.closest('button, a, input, textarea, select')) return;
    focusRdpCanvas();
  }, true);
  window.addEventListener('resize', updateCursorOverlay);
}
