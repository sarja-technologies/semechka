// Unit tests of the follow-the-bottom rules with a fake box (node --test, no browser).
import test from 'node:test';
import assert from 'node:assert/strict';
import { follow } from './follow.ts';

type Listener = (e: any) => void;
function fakeBox(scrollHeight: number, clientHeight: number, top = 0) {
  const handlers = new Map<string, Listener>();
  let st = top;
  const box = {
    scrollHeight, clientHeight,
    // a real box clamps its position to the content
    get scrollTop() { return st; },
    set scrollTop(v: number) { st = Math.max(0, Math.min(v, box.scrollHeight - box.clientHeight)); },
    addEventListener(name: string, fn: Listener) { handlers.set(name, fn); },
    removeEventListener(name: string) { handlers.delete(name); },
    emit(name: string, e: any = {}) { handlers.get(name)?.(e); },
  };
  return box;
}
let resize: (() => void) | null = null;
(globalThis as any).ResizeObserver = class { constructor(cb: () => void) { resize = cb; } observe() {} disconnect() {} };
const content = {} as HTMLElement;
const scrollTo = (box: any, top: number) => { box.scrollTop = top; box.emit('scroll'); };

test('follows the bottom when the content grows', () => {
  const box = fakeBox(1000, 400);
  const f = follow(box as any, content);
  box.scrollHeight = 1500; resize!();
  assert.equal(box.scrollTop, 1100, "the bottom is scrollHeight - clientHeight");
  f.destroy();
});

test('pause holds the position: content growth and the app scrolling to the bottom do not resume it', () => {
  const box = fakeBox(1000, 400);
  const f = follow(box as any, content);
  f.pause();
  assert.equal(f.following, false);
  box.scrollHeight = 1500; resize!();
  assert.equal(box.scrollTop, 600, 'no scroll while paused');
  scrollTo(box, 600);   // the app's own scroll to the bottom, with no reader intent
  assert.equal(f.following, false);
  f.destroy();
});

test('paused, the reader moving down to the bottom releases the hold', () => {
  const box = fakeBox(1000, 400);
  const f = follow(box as any, content);
  box.scrollTop = 300;
  f.pause();
  box.emit('wheel', { deltaY: 120 });   // not at the bottom yet: still held
  assert.equal(f.following, false);
  scrollTo(box, 600);                  // reaches the bottom just after asking to move down
  assert.equal(f.following, true);
  f.destroy();
});

test('paused at the bottom, a downward wheel releases at once', () => {
  const box = fakeBox(1000, 400);
  const f = follow(box as any, content);
  f.pause();
  box.emit('wheel', { deltaY: 50 });
  assert.equal(f.following, true);
  f.destroy();
});

test('stick() releases a pause and goes to the bottom', () => {
  const box = fakeBox(1000, 400);
  const f = follow(box as any, content);
  box.scrollTop = 0;
  f.pause();
  f.stick();
  assert.equal(f.following, true);
  assert.equal(box.scrollTop, 600);
  f.destroy();
});
