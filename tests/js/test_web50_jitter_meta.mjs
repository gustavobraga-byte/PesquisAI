/* web50 — tremido parte 2 (14/12): o cronômetro da mensagem em streaming
   oscilava a altura a cada quadro; responsivo só com ícones na barra.
   Valida (jsdom + leitura do CSS):
   · updateStreamMeta atualiza no máximo 1x/s e é idempotente;
   · scheduleRender usa updateStreamMeta (sem textContent a cada quadro);
   · ResizeObserver ignora a própria rolagem programática (anti-ciclo);
   · scheduleScrollToEnd rola SÍNCRONO quando já colado no fim;
   · no responsivo, .lb-text fica display:none (só ícones) e alvos de 44px.
   Roda: node tests/js/test_web50_jitter_meta.mjs */
import fs from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import { JSDOM } from 'jsdom';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const APP = fs.readFileSync(path.join(HERE, '../../pesquisai/webui/app.js'), 'utf8');
const HTML = fs.readFileSync(path.join(HERE, '../../pesquisai/webui/index.html'), 'utf8');
const CSS = fs.readFileSync(path.join(HERE, '../../pesquisai/webui/app.css'), 'utf8');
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
const doc = win.document;
console.log('\n[0] carregamento');
check('window.__ufvai disponível', !!api);
check('updateStreamMeta exposto', typeof api.updateStreamMeta === 'function');
if (!api) process.exit(1);

/* ---- cronômetro: 1x/s no máximo, idempotente ----------------------------- */
console.log('\n[1] meta do streaming: 1x/s, sem oscilação de altura');
api.handleEvent({ type: 'text.delta', messageID: 'jm1', delta: 'olá mundo' });
flushRaf();
const slot = api.state.stream.jm1;
check('slot de streaming criado', !!slot);
check('meta existe no slot', !!slot && !!slot.meta);

let writes = 0;
const metaEl = slot.meta;
const origDesc = Object.getOwnPropertyDescriptor(win.Node.prototype, 'textContent');
Object.defineProperty(metaEl, 'textContent', {
  configurable: true,
  get() { return origDesc.get.call(this); },
  set(v) { writes++; origDesc.set.call(this, v); },
});

const startedAt0 = slot.startedAt;
api.updateStreamMeta(slot);
const firstTxt = metaEl.textContent;
api.updateStreamMeta(slot);
api.updateStreamMeta(slot);
check('chamadas no mesmo segundo não reescrevem', writes <= 1 && metaEl.textContent === firstTxt);
slot.startedAt = startedAt0 - 2500;   // 2,5 s atrás → o texto muda
slot._metaAt = 0;
api.updateStreamMeta(slot);
check('após 1s, atualiza quando o texto muda', writes >= 1 && metaEl.textContent !== firstTxt);
slot.startedAt = startedAt0;

/* scheduleRender não escreve o cronômetro a cada quadro */
const renderSrc = APP.slice(APP.indexOf('function scheduleRender'), APP.indexOf('function finishReasoningBlocks'));
check('scheduleRender delega ao updateStreamMeta', renderSrc.includes('updateStreamMeta(slot)'));
check('scheduleRender não formata o cronômetro inline', !renderSrc.slice(0, renderSrc.indexOf('updateStreamMeta(slot);')).includes('elapsed.toFixed'));

/* ---- schedule síncrono quando colado -------------------------------------- */
console.log('\n[2] scheduleScrollToEnd síncrono quando colado');
const thread = doc.querySelector('#thread');
let dims = { h: 2000, c: 200 };
let topY = 1800;
Object.defineProperty(thread, 'scrollHeight', { configurable: true, get: () => dims.h });
Object.defineProperty(thread, 'clientHeight', { configurable: true, get: () => dims.c });
Object.defineProperty(thread, 'scrollTop', {
  configurable: true,
  get: () => topY,
  set: (v) => { topY = Number(v) || 0; },
});
api.resetScrollMemory();
topY = 1800;
api.scheduleScrollToEnd(false);
check('colado: rola sem esperar quadro (síncrono)', thread.scrollTop === 1800 && rafQueue.length === 0);
dims.h = 2600;
topY = 1800;
api.lastScrollHeight = 2000;
api.scheduleScrollToEnd(false);
check('conteúdo novo: acompanha na hora', thread.scrollTop === 2400);

/* ---- ResizeObserver anti-ciclo (leitura do código) ------------------------- */
console.log('\n[3] ResizeObserver anti-ciclo');
const roSrc = APP.slice(APP.indexOf('scrollObserver = new ResizeObserver'), APP.indexOf('scrollObserver.observe(box)'));
check('ignora a própria rolagem programática', roSrc.includes('programmaticScrollUntil > Date.now()'));
check('não rola quando já no fim e sem programação', roSrc.includes('noFim'));

/* ---- CSS: responsivo só ícones -------------------------------------------- */
console.log('\n[4] responsivo: só ícones na barra superior');
const mobileStart = CSS.indexOf('@media (max-width: 900px) {\n  .modal-foot {');
const mobileCss = CSS.slice(mobileStart);
check('bloco mobile existe', mobileStart >= 0);
check('rótulos ocultos no responsivo', /\.top-actions \.icon-btn\.labelled \.lb-text\s*\{[^}]*display:\s*none/.test(mobileCss));
check('rótulos NÃO são exibidos em nenhuma largura móvel', !/\.lb-text\s*\{[^}]*display:\s*inline/.test(mobileCss));
check('botões de ícone com 44px', /\.top-actions \.icon-btn\s*\{[^}]*width:\s*44px/.test(mobileCss));


/* ---- explorador: SVG no mesmo estilo, depois do receber ------------------- */
console.log('\n[5] explorador: ícone SVG no mesmo estilo, depois do receber');
{
  const expBtn = doc.querySelector('#explorer-btn');
  const recvBtn = doc.querySelector('#receive-btn-top');
  check('botão explorador existe', !!expBtn);
  const svg = expBtn ? expBtn.querySelector('svg.explorer-icon') : null;
  check('explorador tem SVG de pasta (contorno)', !!svg);
  check('SVG da pasta tem o path da pasta', !!svg && !!svg.querySelector('path'));
  check('SVG tem as mesmas dimensões do compartilhar (18x18)',
    !!svg && svg.getAttribute('width') === '18' && svg.getAttribute('height') === '18');
  check('ícone NÃO é o emoji antigo (📁)', !!expBtn && !expBtn.textContent.includes('📁'));
  check('explorador é o botão SEGUINTE ao receber',
    !!recvBtn && !!expBtn && recvBtn.nextElementSibling === expBtn);
  check('explorador vem antes do menu da sessão',
    !!expBtn && !!(expBtn.nextElementSibling && expBtn.nextElementSibling.id === 'session-menu-btn'));
  check('explorador é ícone nu (sem caixa/rótulo)', !!expBtn && expBtn.classList.contains('bare-top-btn') && !expBtn.classList.contains('labelled') && !expBtn.querySelector('.lb-text'));
}

console.log(`\nRESULTADO: ${pass} passaram, ${fail} falharam`);
dom.window.close();
process.exit(fail === 0 ? 0 : 1);
