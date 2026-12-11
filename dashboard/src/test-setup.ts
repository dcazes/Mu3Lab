import '@testing-library/jest-dom/vitest';
import { afterEach } from 'vitest';
import { forgetApiAnswers } from './lib/useApi';

// Each test starts without answers another test left behind.
afterEach(forgetApiAnswers);

// jsdom lacks a few browser APIs that cmdk and the theme code rely on.
class ResizeObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
}
globalThis.ResizeObserver ??= ResizeObserverStub as unknown as typeof ResizeObserver;
Element.prototype.scrollIntoView ??= function scrollIntoView() {};
window.matchMedia ??= ((query: string) => ({
  matches: false,
  media: query,
  onchange: null,
  addEventListener: () => undefined,
  removeEventListener: () => undefined,
  addListener: () => undefined,
  removeListener: () => undefined,
  dispatchEvent: () => false,
})) as typeof window.matchMedia;
