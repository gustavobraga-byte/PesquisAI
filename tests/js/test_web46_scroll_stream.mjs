/* web46 — rolagem automática robusta + "expandir tudo" em streaming (jsdom).
   Valida: cola no fim em schedule/streaming, pausa só por gesto real do
   usuário, religa perto do fim, touchstart como origem do delta, guarda
   programática e contador de conteúdo novo.
   Roda: node tests/js/test_web46_scroll_stream.mjs (jsdom via node_modules) */
import fs from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import { JSDOM } from 'jsdom';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const APP = fs.readFileSync(path.join(HERE, '../../pesquisai/webui/app.js'), 'utf8');
const HTML = fs.readFileSync(path.join(HERE, '../../pesquisai/webui/index.html'), 'utf8');
const I18N = JSON.parse(fs.readFileSync(path.join(HERE, '../../pesquisai/webui/i18n.json'), 'utf8'));

let pass = 0, fail = 0;
const check = (label, cond) => {
  if (cond) { pass++; console.log('  ok  ' + label); }
  else { fail++; console.log('  FAIL ' + label); }
};

const dom = new JSDOM(HTML, { url: 'http://localhost/', runScripts: 'outside-only' });
const { window: win } = dom;

const fetchMock = async (url) => {
  let body = {};
  if (url.includes('i18n.json')) body = I18N;
  else if (url.includes('/bootstrap')) body = {
    agents: [], models: [], sessions: [], active: {}, commands: [], skills: [],
    engine: {}, locale: 'pt-BR',
  };
  else if (url.includes('/explorer?')) body = { items: [], error: '' };
  else body = { ok: true };
  return { ok: true, status: 200, json: async () => body };
};
class EventSourceMock {
  constructor(url) { this.url = url; this.readyState = 1; setTimeout(() => this.onopen && this.onopen({}), 0); }
  close() { this.readyState = 2; }
}
win.EventSource = EventSourceMock;
win.fetch = fetchMock;
win.matchMedia = () => ({ matches: false, addEventListener(){}, addListener(){}, removeEventListener(){} });
let rafQueue = [];
win.requestAnimationFrame = (cb) => { rafQueue.push(cb); return rafQueue.length; };
const flushRaf = () => {
  let n = 0;
  while (rafQueue.length && n++ < 30) {
    const cbs = rafQueue;
    rafQueue = [];
    cbs.forEach((cb) => cb(0));
  }
};
const realSetTimeout = win.setTimeout.bind(win);
win.setTimeout = (fn, ms) => (ms >= 100 ? 1 : realSetTimeout(fn, ms));
win.setInterval = () => 1;

win.eval(APP);
const api = win.__ufvai;
console.log('\n[0] carregamento');
check('window.__ufvai disponível', !!api);
for (const fn of ['scrollToEnd', 'scheduleScrollToEnd', 'onThreadScroll', 'onScrollIntent', 'onTouchStart', 'noteNewContent', 'resetScrollMemory']) {
  check(`${fn} exposto`, typeof api[fn] === 'function');
}
if (!api) process.exit(1);

const doc = win.document;
const thread = doc.querySelector('#thread');
const jump = doc.querySelector('#jump-btn');
let dims = { h: 1000, c: 200 };
let topY = 0;
Object.defineProperty(thread, 'scrollHeight', { configurable: true, get: () => dims.h });
Object.defineProperty(thread, 'clientHeight', { configurable: true, get: () => dims.c });
Object.defineProperty(thread, 'scrollTop', {
  configurable: true,
  get: () => topY,
  set: (v) => { topY = Number(v) || 0; },
});

/* ---- cola no fim via schedule (2 quadros) -------------------------------- */
console.log('\n[1] scheduleScrollToEnd cola no fim');
api.resetScrollMemory();
topY = 0;
api.scheduleScrollToEnd(false);
flushRaf();
check('scrollTop = scrollHeight - clientHeight', thread.scrollTop === 800);
check('autoScroll ligado', api.state.autoScroll === true);
check('botão de salto oculto', jump.hidden === true);

/* ---- streaming: tool.started expande (expandir tudo) e rola -------------- */
console.log('\n[2] streaming: ferramenta nasce aberta e rola');
api.setAllExpanded(true);
dims.h = 1600;
topY = 0;
api.handleEvent({ type: 'tool.started', messageID: 'm1', callID: 'c1', name: 'bash', input: { command: 'ls' } });
flushRaf();
const slot = api.state.stream.m1;
check('slot de streaming criado', !!slot);
check('bloco de ferramenta ABERTO (expandir tudo)', !!(slot && slot.tools.c1 && slot.tools.c1.open === true));
check('rolou para o fim após a inserção', thread.scrollTop === 1400);

api.handleEvent({ type: 'text.delta', messageID: 'm1', delta: 'olá' });
flushRaf();
check('texto do streaming renderizado', !!slot && slot.answer.textContent.includes('olá'));

/* ---- gesto real do usuário pausa; schedule vira no-op --------------------- */
console.log('\n[3] gesto de subida pausa a rolagem');
api.onScrollIntent({ deltaY: -120 });
check('autoScroll pausado', api.state.autoScroll === false);
check('botão de salto visível', jump.hidden === false);
dims.h = 2000;
topY = 500;
api.scheduleScrollToEnd(false);
flushRaf();
check('schedule NÃO rola quando pausado', thread.scrollTop === 500);
api.scrollToEnd(false);
check('scrollToEnd(false) NÃO rola quando pausado', thread.scrollTop === 500);

/* ---- voltar perto do fim religa sozinho ---------------------------------- */
console.log('\n[4] perto do fim religa');
topY = 1750; // dist = 2000-1750-200 = 50 <= 120
api.onThreadScroll();
check('autoScroll religado', api.state.autoScroll === true);
check('botão de salto oculto de novo', jump.hidden === true);

/* ---- touch: touchstart é a origem; sem ele, touchmove é ignorado -------- */
console.log('\n[5] touchstart/touchmove');
api.state.autoScroll = true;
api.onTouchStart({ touches: [{ clientY: 500 }] });
api.onScrollIntent({ touches: [{ clientY: 620 }] }); // dedo desce → conteúdo sobe
check('arrasto para cima pausa', api.state.autoScroll === false);
api.onTouchEnd();
api.state.autoScroll = true;
api.onScrollIntent({ touches: [{ clientY: 100 }] }); // sem touchstart em curso
check('touchmove sem touchstart é ignorado', api.state.autoScroll === true);

/* ---- guarda programática: nosso próprio scroll não pausa ----------------- */
console.log('\n[6] rolagem programática não é gesto');
api.resetScrollMemory();
dims.h = 2000;
topY = 0;
api.scrollToEnd(true);
check('scrollToEnd(true) foi ao fim', thread.scrollTop === 1800 && api.state.autoScroll === true);
topY = 10; // simula o evento scroll tardio de um re-render (longe do fim)
api.onThreadScroll();
check('autoScroll NÃO pausou pela guarda', api.state.autoScroll === true);

/* ---- contador de conteúdo novo -------------------------------------------- */
console.log('\n[7] contador de novas');
api.resetScrollMemory();
api.state.autoScroll = false;
api.noteNewContent(1);
api.noteNewContent(1);
check('conta conteúdo novo', api.state.newSinceScroll === 2);
check('rótulo do botão mostra ↓ 2', jump.textContent.includes('2'));


/* ---- tremido no fim (14/12): idempotência + guarda de fim ---------------- */
console.log('\n[8] tremido no fim: sem ciclo de layout');
{
  // já no fim: scrollToEnd não deve tocar no scrollTop nem no botão
  api.resetScrollMemory();
  dims.h = 2000;
  topY = 1800;
  const before = thread.scrollTop;
  api.scrollToEnd(false);
  check('já no fim: scrollToEnd é no-op', thread.scrollTop === before);
  check('botão continua oculto', jump.hidden === true);

  // showJump repetido não muda nada quando o estado não muda
  const lblBefore = jump.getAttribute('aria-label');
  api.showJump(false);
  api.showJump(false);
  check('showJump(false) repetido é idempotente', jump.hidden === true && jump.getAttribute('aria-label') === lblBefore);

  // conteúdo novo continua rolando (o no-op não pode travar o acompanhamento)
  dims.h = 2600;
  topY = 1800;
  api.scheduleScrollToEnd(false);
  flushRaf();
  check('conteúdo novo ainda rola para o fim', thread.scrollTop === 2400);

  // CSS: o botão não pode ocupar altura quando oculto (visibility, não display)
  const css = fs.readFileSync(path.join(HERE, '../../pesquisai/webui/app.css'), 'utf8');
  check('#jump-btn[hidden] usa visibility (sem mudar scrollHeight)',
    /\.jump-btn\[hidden\]\s*\{[^}]*visibility:\s*hidden/.test(css));
  check('#jump-btn[hidden] NÃO usa display:none',
    !/\.jump-btn\[hidden\]\s*\{[^}]*display:\s*none/.test(css));
}

console.log(`\nRESULTADO: ${pass} passaram, ${fail} falharam`);
dom.window.close();
process.exit(fail === 0 ? 0 : 1);
