/* web53 — tremido parte 6 (14/12): a cauda não é mais re-parseada por token.
   O que ainda fazia a tela tremer:
   · appendStreamText chamava md() + innerHTML na CAUDA INTEIRA a cada
     fragmento → o parágrafo em curso era re-layoutado ~30x/s;
   · a rolagem do navegador (scroll anchoring) brigava com a nossa;
   · a barra de rolagem aparecia/sumia → mudava a largura do texto;
   · durante o streaming, a distância ao fim (que cresce sozinha entre dois
     quadros) era lida como "o usuário saiu do fim" e desligava o acompanhar.
   Roda: node tests/js/test_web53_tail_incremental.mjs */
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
  else if (url.includes('/messages')) body = { messages: [] };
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
// guarda de rolagem programática sempre expirada (queremos testar o caminho
// de GESTO/distância, não o de rolagem nossa)
win.Date.now = () => 1e15;

win.eval(APP);
const api = win.__ufvai;
const doc = win.document;
if (!api) { console.log('FAIL: __ufvai ausente'); process.exit(1); }
api.state.sessionId = 'ses-teste';

/* ------------------------------------------------------------------ */
console.log('\n[0] CSS: sem âncora do navegador, sem barra oscilante');
const threadRule = CSS.slice(CSS.indexOf('.thread {'), CSS.indexOf('.thread {') + 900);
check('overflow-anchor: none no .thread', /overflow-anchor:\s*none/.test(threadRule));
check('scrollbar-gutter: stable no .thread', /scrollbar-gutter:\s*stable/.test(threadRule));
check('overscroll-behavior: contain no .thread', /overscroll-behavior:\s*contain/.test(threadRule));

/* ------------------------------------------------------------------ */
console.log('\n[1] caminho rápido: texto puro NÃO re-parseia a cauda');
api.setRunning(true);
api.handleEvent({ type: 'text.delta', messageID: 'a1', delta: 'Olá' });
flushRaf();
const slot = api.state.stream.a1;
check('slot criado', !!slot);
check('cauda criada', !!(slot._streamTailEl && slot._streamTailEl.parentNode === slot.answer));
check('_tailOpen ligado', slot._tailOpen === true);
const tailEl = slot._streamTailEl;
// sonda de identidade: se a cauda fosse re-parseada (innerHTML), o parágrafo
// seria outro objeto e a marca sumiria.
const primeiroBloco = tailEl.firstElementChild;
primeiroBloco.__probe = 'intacto';
check('cauda tem um bloco (<p>)', !!primeiroBloco && primeiroBloco.tagName === 'P');
const textoAntes = tailEl.textContent;

// fragmento comum: mesma linha, sem marcação
slot.text += ' mundo';
const mudou = api.appendStreamText(slot);
check('appendStreamText reporta mudança', mudou === true);
check('cauda continua o MESMO elemento', slot._streamTailEl === tailEl);
check('bloco NÃO foi re-parseado', tailEl.firstElementChild === primeiroBloco && primeiroBloco.__probe === 'intacto');
check('texto cresceu no lugar', tailEl.textContent === textoAntes + ' mundo');
const noTexto = tailEl.__lastText;
check('nó de texto registrado para o próximo append', !!noTexto && noTexto.nodeType === 3);

// segundo fragmento: reaproveita o MESMO nó de texto
const valorAntes = noTexto.nodeValue;
slot.text += '!';
api.appendStreamText(slot);
check('segundo append usa o mesmo nó de texto', tailEl.__lastText === noTexto);
check('nodeValue cresceu no lugar', noTexto.nodeValue === valorAntes + '!');
check('conteúdo visível correto', tailEl.textContent.includes('Olá mundo!'));

/* ------------------------------------------------------------------ */
console.log('\n[2] quebra de linha re-renderiza a cauda (estrutura pode mudar)');
slot.text += '\nsegunda linha';
const mudou2 = api.appendStreamText(slot);
check('mudança reportada', mudou2 === true);
check('cauda continua o mesmo elemento', slot._streamTailEl === tailEl);
check('texto das duas linhas presente', /Olá mundo/.test(tailEl.textContent) && /segunda linha/.test(tailEl.textContent));
check('nó de texto anterior invalidado (re-parse)', tailEl.__lastText !== noTexto);

/* ------------------------------------------------------------------ */
console.log('\n[3] marcação inline força re-parse (não mostra "**" cru)');
slot.text += ' **forte**';
api.appendStreamText(slot);
check('negrito virou elemento', !!tailEl.querySelector('strong, b'));

/* ------------------------------------------------------------------ */
console.log('\n[4] bloco novo (linha em branco) vira prefixo estável');
const antesBlocos = slot.answer.children.length;
slot.text += '\n\nSegundo parágrafo.';
api.appendStreamText(slot);
check('answer ganhou nós', slot.answer.children.length > antesBlocos);
check('primeiro parágrafo intacto', /Olá mundo/.test(slot.answer.textContent));
check('segundo parágrafo presente', /Segundo parágrafo/.test(slot.answer.textContent));
check('NUNCA existe mais de uma cauda', slot.answer.querySelectorAll('.stream-tail').length === 1);

console.log('\n[4b] tabela/lista não duplica conteúdo na troca de prefixo');
const slotTab = api.streamSlot ? null : null;
slot.text += '\n\n| a | b |\n| - | - |\n| 1 | 2 |';
api.appendStreamText(slot);
const antesTab = (slot.answer.textContent.match(/\|/g) || []).length;
slot.text += '\n| 3 | 4 |';
api.appendStreamText(slot);
check('tabela evoluiu sem duplicar linhas', slot.answer.textContent.includes('3') && slot.answer.querySelectorAll('.stream-tail').length === 1);
check('nenhum texto duplicado do segundo parágrafo', (slot.answer.textContent.match(/Segundo parágrafo/g) || []).length === 1);

/* ------------------------------------------------------------------ */
console.log('\n[5] no streaming, a distância ao fim NÃO desliga o acompanhar');
const thread = doc.querySelector('#thread');
let altura = 1000;
Object.defineProperty(thread, 'scrollHeight', { configurable: true, get: () => altura });
Object.defineProperty(thread, 'clientHeight', { configurable: true, get: () => 400 });
let topo = 600;
Object.defineProperty(thread, 'scrollTop', {
  configurable: true,
  get: () => topo,
  set: (v) => { topo = Math.max(0, Math.min(v, altura - 400)); },
});
api.state.autoScroll = true;
api.state.running = true;
// conteúdo cresceu 300px entre dois quadros: dist = 300 (acima do limiar 120)
altura = 1300;
api.onThreadScroll();
check('autoScroll continua ligado durante o streaming', api.state.autoScroll === true);
check('botão "ir ao fim" segue oculto', doc.querySelector('#jump-btn').hidden === true);

console.log('\n[6] fora do streaming, a distância volta a decidir (gesto)');
api.setRunning(false);
api.state.autoScroll = true;
api.onThreadScroll();
check('fora do streaming, longe do fim desliga', api.state.autoScroll === false);
check('botão "ir ao fim" aparece', doc.querySelector('#jump-btn').hidden === false);

/* ------------------------------------------------------------------ */
console.log('\n[7] fim do turno: render final zera o incremental');
api.state.running = true;
api.handleEvent({ type: 'text.ended', messageID: 'a1', text: slot.text });
flushRaf();
check('_tailOpen desligado', slot._tailOpen === false);
check('_renderedText sincronizado', slot._renderedText === slot.text);
check('render final com parágrafos', slot.answer.querySelectorAll('p').length >= 2);

console.log(`\nRESULTADO: ${pass} passaram, ${fail} falharam`);
dom.window.close();
process.exit(fail === 0 ? 0 : 1);
