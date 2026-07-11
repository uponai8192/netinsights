import '@testing-library/jest-dom/vitest';
import { afterEach, vi } from 'vitest';
import { cleanup } from '@testing-library/react';

// jsdom doesn't implement ResizeObserver, which several Radix primitives
// (Popover, Select, RadioGroup) reach for at mount time. Stub it so component
// tests that render those primitives don't crash with "ResizeObserver is not
// defined". Real-browser smoke testing exercises the actual implementation.
class ResizeObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
}
// @ts-expect-error — installing a minimal polyfill onto the jsdom global.
globalThis.ResizeObserver = globalThis.ResizeObserver ?? ResizeObserverStub;

// jsdom also doesn't implement Element pointer-capture or scrollIntoView,
// which Radix Select calls when an option is activated. Without these the
// click handler crashes with "target.hasPointerCapture is not a function".
// Same shape as the ResizeObserver stub — minimal no-op polyfill so
// component tests can exercise Select interactions.
if (typeof Element !== 'undefined') {
  Element.prototype.hasPointerCapture ??= vi.fn(() => false);
  Element.prototype.setPointerCapture ??= vi.fn();
  Element.prototype.releasePointerCapture ??= vi.fn();
  Element.prototype.scrollIntoView ??= vi.fn();
}

afterEach(() => {
  cleanup();
});
