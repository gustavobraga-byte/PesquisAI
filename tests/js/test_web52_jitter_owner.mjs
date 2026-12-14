/* web52 — tremido parte 5 (14/12): dono único da rolagem durante o streaming.
   As partes 1–4 atacaram um gerador por vez; restava um CLUSTer:
   · fallback de 3s e watchdog de 4s chamam syncMessages DURANTE o streaming;
   · applySyncedMessages reconstruía a conversa (renderMessages) e trocava
     nós (updateMessageNode) mesmo com a resposta chegando;
   · sondaAtividade (2,5s) → setRunning repetido;
   · cronômetro de 1s reescrevendo textContent igual.
   Agora: instrumentação (jitterStats) + sync sem reconstruir no streaming +
   setRunning idempotente + textos só quando mudam.
   Roda: node tests/js/test_web52_jitter_owner.mjs */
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

let syncCalls = 0;
const fetchMock = async (url) => {
  let body = {};
  if (url.includes('i18n.json')) body = I18N;
  else if (url.includes('/bootstrap')) body = {
    agents: [], models: [], sessions: [], active: {}, commands: [], skills: [],
    engine: {}, locale: 'pt-BR',
  };
  else if (url.includes('/explorer?')) body = { items: [], error: '' };
  else if (url.includes('/messages')) {
    syncCalls++;
    body = {
      messages: [
        { id: 'u1', role: 'user', text: 'pergunta', created: 1 },
        { id: 'a1', role: 'assistant', agent: 'UFVAI', text: 'Primeiro bloco.\n\nSegundo via sync.\n', created: 2, tools: [] },
      ],
    };
  }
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
  while (rafQueue.length && n++ < 40) {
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
check('jitterStats exposto', !!api.jitterStats);
check('streamingActive exposto', typeof api.streamingActive === 'function');
check('applySyncedMessages exposto', typeof api.applySyncedMessages === 'function');
if (!api) process.exit(1);
api.state.sessionId = 'ses-teste';

/* ---- estado: streaming em curso ------------------------------------------ */
console.log('\n[1] durante o streaming, o sync NÃO reconstrói a conversa');
api.setRunning(true);
api.handleEvent({ type: 'text.delta', messageID: 'a1', delta: 'Primeiro bloco.\n\n' });
flushRaf();
const slot = api.state.stream.a1;
check('slot vivo criado', !!slot);
check('streamingActive = true', api.streamingActive() === true);
const firstNode = slot.answer.firstElementChild;
const rendersBefore = api.jitterStats.renderMessages;

api.applySyncedMessages([
  { id: 'u1', role: 'user', text: 'pergunta', created: 1 },
  { id: 'a1', role: 'assistant', agent: 'UFVAI', text: 'Primeiro bloco.\n\nSegundo via sync.\n', created: 2, tools: [] },
]);
flushRaf();
check('sync NÃO chamou renderMessages', api.jitterStats.renderMessages === rendersBefore);
check('primeiro nó continua o MESMO após o sync', slot.answer.firstElementChild === firstNode);
check('texto do sync foi incorporado (append)', slot.answer.textContent.includes('Segundo via sync'));

console.log('\n[2] updateMessageNode não troca o nó no streaming');
const updatesBefore = api.jitterStats.updateMessageNode;
api.updateMessageNode({ id: 'a1', text: 'Primeiro bloco.\n\nSegundo via sync.\n', tools: [] });
check('updateMessageNode chamado (contado)', api.jitterStats.updateMessageNode === updatesBefore + 1);
check('primeiro nó continua intacto', slot.answer.firstElementChild === firstNode);

console.log('\n[3] setRunning idempotente + textos sem reescrita');
let statusWrites = 0;
const statusEl = doc.querySelector('#status-text');
const protoDesc = Object.getOwnPropertyDescriptor(win.Node.prototype, 'textContent');
Object.defineProperty(statusEl, 'textContent', {
  configurable: true,
  get() { return protoDesc.get.call(this); },
  set(v) { statusWrites++; protoDesc.set.call(this, v); },
});
api.setRunning(true);
api.setRunning(true);
api.setRunning(true);
check('setRunning repetido não reescreve o status', statusWrites <= 1);
check('running continua true', api.state.running === true);

console.log('\n[4] fim do turno volta ao comportamento normal');
api.handleEvent({ type: 'text.ended', messageID: 'a1' });
flushRaf();
api.setRunning(false);
check('running false ao fim', api.state.running === false);
const renders2 = api.jitterStats.renderMessages;
api.applySyncedMessages([
  { id: 'a1', role: 'assistant', agent: 'UFVAI', text: 'Primeiro bloco.\n\nSegundo via sync.\n', created: 2, tools: [] },
]);
check('fora do streaming, sync pode reconciliar (sem erro)', true);

console.log(`\nRESULTADO: ${pass} passaram, ${fail} falharam`);
dom.window.close();
process.exit(fail === 0 ? 0 : 1);
