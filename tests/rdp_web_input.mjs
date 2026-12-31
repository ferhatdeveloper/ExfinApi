import { pathToFileURL } from 'node:url';
import assert from 'node:assert/strict';

const inputPath = process.argv[2];
if (!inputPath) {
  console.error('usage: node rdp_web_input.mjs <input.js>');
  process.exit(2);
}

class MiniTarget {
  constructor() {
    this.listeners = new Map();
  }
  addEventListener(type, fn) {
    const list = this.listeners.get(type) || [];
    list.push(fn);
    this.listeners.set(type, list);
  }
  dispatch(type, event) {
    event.target = event.target || this;
    event.preventDefault = event.preventDefault || (() => {});
    event.stopPropagation = event.stopPropagation || (() => {});
    for (const fn of this.listeners.get(type) || []) fn(event);
  }
}

function makeDom() {
  const windowTarget = new MiniTarget();
  const documentTarget = new MiniTarget();
  const canvas = new MiniTarget();
  canvas.width = 200;
  canvas.height = 100;
  canvas.tabIndex = 0;
  canvas.style = {};
  canvas.getBoundingClientRect = () => ({ left: 0, top: 0, width: 200, height: 100 });
  canvas.focus = () => {
    document.activeElement = canvas;
  };

  const body = {
    classList: {
      classes: new Set(['session']),
      contains(name) { return this.classes.has(name); },
      toggle() {},
      add(name) { this.classes.add(name); },
      remove(name) { this.classes.delete(name); },
    },
  };

  const document = Object.assign(documentTarget, {
    body,
    hidden: false,
    activeElement: null,
    getElementById() { return null; },
  });

  const window = Object.assign(windowTarget, {
    addEventListener: windowTarget.addEventListener.bind(windowTarget),
  });

  globalThis.window = window;
  globalThis.document = document;
  globalThis.Document = function Document() {};
  return { window: windowTarget, document: documentTarget, canvas, body };
}

function makeSession() {
  const events = [];
  const DeviceEvent = {
    mouseMove: (x, y) => ({ kind: 'move', x, y }),
    mouseButtonPressed: (button) => ({ kind: 'down', button }),
    mouseButtonReleased: (button) => ({ kind: 'up', button }),
    keyPressed: (scancode) => ({ kind: 'kd', scancode }),
    keyReleased: (scancode) => ({ kind: 'ku', scancode }),
    unicodePressed: (char) => ({ kind: 'ud', char }),
    unicodeReleased: (char) => ({ kind: 'uu', char }),
    wheelRotations: () => ({ kind: 'wheel' }),
  };
  class InputTransaction {
    constructor() { this.items = []; }
    addEvent(event) { this.items.push(event); }
  }
  const session = {
    applyInputs(tx) { events.push(...tx.items); },
  };
  return { events, DeviceEvent, InputTransaction, session };
}

function touch(id, x, y) {
  return { identifier: id, clientX: x, clientY: y };
}

function touchEvent(changed, remaining) {
  return { changedTouches: changed, touches: remaining };
}

function keyEvent(partial) {
  return {
    code: '',
    key: '',
    target: null,
    ctrlKey: false,
    metaKey: false,
    altKey: false,
    isComposing: false,
    preventDefault() {},
    stopPropagation() {},
    ...partial,
  };
}

function buttons(events, kind) {
  return events.filter((event) => event.kind === kind).map((event) => event.button);
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

const { canvas, window } = makeDom();
const { events, DeviceEvent, InputTransaction, session } = makeSession();
const module = await import(pathToFileURL(inputPath).href);
module.setupInputHandlers(canvas, session, { DeviceEvent, InputTransaction });

events.length = 0;
canvas.dispatch('touchstart', touchEvent([touch(1, 40, 40)], [touch(1, 40, 40)]));
await sleep(80);
canvas.dispatch('touchend', touchEvent([touch(1, 40, 40)], []));
assert.deepEqual(buttons(events, 'down'), [0], 'one-finger tap should press the left button');
assert.deepEqual(buttons(events, 'up'), [0], 'one-finger tap should release the left button');
assert.equal(buttons(events, 'down').includes(2), false, 'one-finger tap must not right-click');

events.length = 0;
canvas.dispatch('touchstart', touchEvent([touch(1, 50, 50)], [touch(1, 50, 50)]));
canvas.dispatch('touchstart', touchEvent([touch(2, 70, 52)], [touch(1, 50, 50), touch(2, 70, 52)]));
canvas.dispatch('touchend', touchEvent([touch(1, 50, 50)], [touch(2, 70, 52)]));
canvas.dispatch('touchend', touchEvent([touch(2, 70, 52)], []));
assert.deepEqual(buttons(events, 'down'), [2], 'two-finger tap should press the right button');
assert.deepEqual(buttons(events, 'up'), [2], 'two-finger tap should release the right button');

events.length = 0;
canvas.dispatch('touchstart', touchEvent([touch(1, 42, 44)], [touch(1, 42, 44)]));
await sleep(80);
canvas.dispatch('touchend', touchEvent([touch(1, 42, 44)], []));
assert.deepEqual(buttons(events, 'down'), [0], 'one-finger tap after two-finger right-click must still left-click');
assert.deepEqual(buttons(events, 'up'), [0], 'left button must release after the follow-up tap');

events.length = 0;
canvas.dispatch('touchstart', touchEvent([touch(1, 30, 30)], [touch(1, 30, 30)]));
canvas.dispatch('touchcancel', touchEvent([touch(1, 30, 30)], []));
canvas.dispatch('touchstart', touchEvent([touch(1, 33, 31)], [touch(1, 33, 31)]));
await sleep(80);
canvas.dispatch('touchend', touchEvent([touch(1, 33, 31)], []));
assert.deepEqual(buttons(events, 'down'), [0], 'tap after a cancelled gesture must left-click');
assert.deepEqual(buttons(events, 'up'), [0], 'tap after cancel must release left');

events.length = 0;
window.dispatch('keydown', keyEvent({ code: 'KeyA', key: 'a', target: document.body }));
window.dispatch('keyup', keyEvent({ code: 'KeyA', key: 'a', target: document.body }));
window.dispatch('keydown', keyEvent({ code: 'Enter', key: 'Enter', target: document.body }));
window.dispatch('keyup', keyEvent({ code: 'Enter', key: 'Enter', target: document.body }));
window.dispatch('keydown', keyEvent({ code: 'Tab', key: 'Tab', target: document.body }));
window.dispatch('keyup', keyEvent({ code: 'Tab', key: 'Tab', target: document.body }));
window.dispatch('keydown', keyEvent({ code: 'Escape', key: 'Escape', target: document.body }));
window.dispatch('keyup', keyEvent({ code: 'Escape', key: 'Escape', target: document.body }));
window.dispatch('keydown', keyEvent({ code: 'Backspace', key: 'Backspace', target: document.body }));
window.dispatch('keyup', keyEvent({ code: 'Backspace', key: 'Backspace', target: document.body }));
window.dispatch('keydown', keyEvent({ code: 'ArrowLeft', key: 'ArrowLeft', target: document.body }));
window.dispatch('keyup', keyEvent({ code: 'ArrowLeft', key: 'ArrowLeft', target: document.body }));
window.dispatch('keydown', keyEvent({ code: 'ControlLeft', key: 'Control', target: document.body }));
window.dispatch('keydown', keyEvent({ code: 'KeyC', key: 'c', ctrlKey: true, target: document.body }));
window.dispatch('keyup', keyEvent({ code: 'KeyC', key: 'c', ctrlKey: true, target: document.body }));
window.dispatch('keyup', keyEvent({ code: 'ControlLeft', key: 'Control', target: document.body }));
window.dispatch('keydown', keyEvent({ code: 'BracketLeft', key: 'ğ', target: document.body }));
window.dispatch('keyup', keyEvent({ code: 'BracketLeft', key: 'ğ', target: document.body }));

const downs = events.filter((event) => event.kind === 'kd').map((event) => event.scancode);
assert.ok(downs.includes(0x1E), 'letter A should reach the session handler');
assert.ok(downs.includes(0x1C), 'Enter should reach the session handler');
assert.ok(downs.includes(0x0F), 'Tab should reach the session handler');
assert.ok(downs.includes(0x01), 'Escape should reach the session handler');
assert.ok(downs.includes(0x0E), 'Backspace should reach the session handler');
assert.ok(downs.includes(0xE04B), 'Left arrow should reach the session handler');
assert.ok(downs.includes(0x1D) && downs.includes(0x2E), 'Ctrl+C should reach the session handler');
assert.ok(downs.includes(0x1A), 'Turkish layout ğ uses BracketLeft scancode');

console.log('rdp web input ok');
