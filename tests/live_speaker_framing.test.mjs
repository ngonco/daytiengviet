// Exercise LivePreview speaker circle click, drag, wheel zoom, and CSS stacking without DOM emulation.
import test from 'node:test';
import assert from 'node:assert/strict';
import { registerHooks } from 'node:module';
import { readFileSync, existsSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import ts from 'typescript';

const fakeReact = 'data:text/javascript,' + encodeURIComponent(`
export default {};
export const useState=(v)=>globalThis.__liveHooks.state(v),
 useRef=(v)=>globalThis.__liveHooks.ref(v),
 useEffect=(fn,deps)=>globalThis.__liveHooks.effect(fn,deps),
 useLayoutEffect=(fn,deps)=>globalThis.__liveHooks.layout(fn,deps),
 useMemo=(fn)=>fn(),
 useCallback=(fn)=>fn;
`);

registerHooks({
 resolve(specifier, context, next) {
  if (specifier === 'react' && context.parentURL?.includes('/frontend/')) return { url: fakeReact, shortCircuit: true };
  if (specifier.startsWith('./') && context.parentURL?.includes('/frontend/')) {
   for (const suffix of ['.ts', '.tsx']) {
    const url = new URL(specifier + suffix, context.parentURL);
    if (existsSync(fileURLToPath(url))) return { url: url.href, shortCircuit: true };
   }
  }
  return next(specifier, context);
 },
 load(url, context, next) {
  if (url.includes('/frontend/') && url.endsWith('.tsx')) {
   return {
    format: 'module',
    source: ts.transpileModule(readFileSync(fileURLToPath(url), 'utf8'), {
     compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
    }).outputText,
    shortCircuit: true,
   };
  }
  return next(url, context);
 },
});

const { default: LivePreview } = await import('../frontend/LivePreview.tsx');

function nodes(tree) {
 return Array.isArray(tree) ? tree.flatMap(nodes) : tree && typeof tree === 'object' && tree.props ? [tree, ...nodes(tree.props.children)] : [];
}

function mount(extraOptions = {}) {
 let index = 0;
 const values = [], effects = [], frames = [];
 const scene = {
  sequence: 1,
  width: 540,
  height: 960,
  geometry: { photo: [23, 48, 494, 283], speaker: [150, 690, 240, 240], radius: 18, speaker_radius: 120, circle: true },
  speaker_transform: { left: -195, top: -8, width: 576, height: 324 },
  page: 'data:image/png;base64,AA==',
  subtitle: null,
  subtitle_rect: null,
  source: { file: 'source.mp4', state: 'original' },
  animate_media: true,
  layers: { base: 'data:image/png;base64,AA==', vi: 'data:image/png;base64,AA==', en: 'data:image/png;base64,AA==', chunks: null },
  photos: ['data:image/png;base64,AA=='],
 };
 const hooks = {
  state(v) {
   const at = index++;
   if (!(at in values)) values[at] = typeof v === 'function' ? v() : v;
   return [values[at], next => { values[at] = typeof next === 'function' ? next(values[at]) : next; }];
  },
  ref(v) {
   const at = index++;
   return values[at] ?? (values[at] = { current: v });
  },
  effect(fn, deps) { effects.push({ fn, deps }); },
  layout() {},
 };
 const props = {
  onPhotoSearch() {},
  controllerRef: { current: null },
  seekRequest: null,
  onOutputTime() {},
  initialOutput: 0,
  project: { id: 'p1', revision: 1, metadata: { duration: 10, width: 1280, height: 720 } },
  plan: { cuts: [], pauses: [], lessons: [{ id: 'l1', start: 0, end: 10, vi: 'Xin chao', en: 'Hello', chunks: [] }], captions: [] },
  options: { ratio: '9:16', portrait_layout: 'circle', speaker_size: 0.25, video_frames: {}, ...extraOptions },
  videoRef: { current: null },
  busy: false,
  dirty: false,
  onTime() {},
  onPlay() {},
  onPrepare() {},
  onSizeChange() {},
  onLayoutChange() {},
  onFrameChange(key, frame) {
   frames.push({ key, frame });
   props.options = { ...props.options, video_frames: { ...props.options.video_frames, [key]: frame } };
  },
 };
 return {
  frames,
  props,
  setScene() { if (values.length === 0) this.render(); values[2] = scene; },
  render() {
   index = 0;
   effects.length = 0;
   globalThis.__liveHooks = hooks;
   return nodes(LivePreview(props));
  },
  attachWheel(el) {
   const speaker = this.render().find(n => typeof n.props.className === 'string' && n.props.className.includes('live-speaker'));
   const effect = effects.find(e => e.fn.toString().includes("addEventListener('wheel'"));
   assert.ok(effect);
   speaker.props.ref.current = el;
   return effect.fn();
  },
 };
}

test('CSS stacking places live-speaker and live-subtitle above live-page and live-text-layer', () => {
 const css = readFileSync(new URL('../frontend/style.css', import.meta.url), 'utf8');
 const zOf = selector => {
  const matches = [...css.matchAll(new RegExp(`${selector.replace('.', '\\.')}\\{[^}]*z-index:(\\d+)`, 'g'))];
  assert.ok(matches.length > 0, `Missing z-index for ${selector}`);
  return Number(matches.at(-1)[1]);
 };
 const pageZ = zOf('.live-page');
 const textZ = zOf('.live-text-layer');
 const speakerZ = zOf('.live-speaker');
 const subtitleZ = zOf('.live-subtitle');
 assert.ok(speakerZ > pageZ && speakerZ > textZ, `Expected .live-speaker (${speakerZ}) above .live-page (${pageZ}) and .live-text-layer (${textZ})`);
 assert.ok(subtitleZ > speakerZ, `Expected .live-subtitle (${subtitleZ}) above .live-speaker (${speakerZ})`);
});

test('clicking speaker circle toggles zoom/framing controls without mutating video_frames; dragging pans cleanly', () => {
 const m = mount();
 m.setScene();
 let tree = m.render();
 const speaker = tree.find(n => typeof n.props.className === 'string' && n.props.className.includes('live-speaker'));
 const details = tree.find(n => n.type === 'details' && typeof n.props.className === 'string' && n.props.className.includes('frame-settings'));
 assert.ok(speaker);
 assert.equal(details.props.open, false);

 // Click without moving (>= 4px): toggles popover open and does not fire onFrameChange.
 speaker.props.onPointerDown({ pointerId: 1, clientX: 100, clientY: 100, currentTarget: { setPointerCapture() {}, getBoundingClientRect: () => ({ width: 200, height: 200 }) } });
 speaker.props.onPointerMove({ clientX: 101, clientY: 101 });
 speaker.props.onPointerUp();
 assert.equal(m.frames.length, 0);

 tree = m.render();
 assert.equal(tree.find(n => n.type === 'details' && n.props.className.includes('frame-settings')).props.open, true);

 // Zoom buttons inside the opened popover step zoom within bounds.
 tree.find(n => n.type === 'button' && n.props['aria-label'] === 'Phóng to video').props.onClick();
 assert.equal(m.frames.at(-1).key, '9:16');
 assert.equal(m.frames.at(-1).frame.zoom, 1.1);
 tree = m.render();
 tree.find(n => n.type === 'button' && n.props['aria-label'] === 'Thu nhỏ video').props.onClick();
 assert.equal(m.frames.at(-1).frame.zoom, 1);

 // Dragging >= 4px keeps popover open and pans x/y while preserving zoom=1 (no contain zoom multiplication).
 const speaker2 = m.render().find(n => typeof n.props.className === 'string' && n.props.className.includes('live-speaker'));
 speaker2.props.onPointerDown({ pointerId: 2, clientX: 100, clientY: 100, currentTarget: { setPointerCapture() {}, getBoundingClientRect: () => ({ width: 200, height: 200 }) } });
 speaker2.props.onPointerMove({ clientX: 120, clientY: 80 });
 speaker2.props.onPointerUp();
 assert.deepEqual(m.frames.at(-1).frame, { zoom: 1, x: 0.1, y: -0.1 });
 assert.equal(m.render().find(n => n.type === 'details' && n.props.className.includes('frame-settings')).props.open, true);
});

test('wheel over speaker circle zooms in/out within bounds and prevents page scroll', () => {
 const m = mount();
 m.setScene();
 m.render();
 let wheelFn, prevented = 0, stopped = 0, removed = 0;
 const el = {
  addEventListener(name, fn, opts) { if (name === 'wheel') { assert.equal(opts.passive, false); wheelFn = fn; } },
  removeEventListener(name) { if (name === 'wheel') removed++; },
 };
 const cleanup = m.attachWheel(el);
 assert.equal(typeof wheelFn, 'function');

 wheelFn({ deltaY: -100, deltaMode: 0, preventDefault() { prevented++; }, stopPropagation() { stopped++; } });
 assert.equal(prevented, 1);
 assert.equal(stopped, 1);
 assert.ok(m.frames.at(-1).frame.zoom > 1);

 // Re-render so wheelState updates, then scroll down far to check 0.25 lower bound.
 m.render();
 wheelFn({ deltaY: 5000, deltaMode: 0, preventDefault() { prevented++; }, stopPropagation() { stopped++; } });
 assert.equal(m.frames.at(-1).frame.zoom, 0.25);

 // Scroll up far to check 4.0 upper bound.
 m.render();
 wheelFn({ deltaY: -5000, deltaMode: 0, preventDefault() { prevented++; }, stopPropagation() { stopped++; } });
 assert.equal(m.frames.at(-1).frame.zoom, 4);

 cleanup();
 assert.equal(removed, 1);
});
