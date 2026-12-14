/* web51 — tremido parte 3 (14/12): streaming append-only.
   Antes, scheduleRender re-renderizava o markdown INTEIRO a cada fragmento
   (md() do início + highlightCode de todo o código) e só depois rolava —
   em resposta longa isso passava do orçamento do quadro e a vista tremia
   ("rola e para"). Agora: o texto é acrescido ao DOM (só o último bloco é
   re-renderizado) e KaTeX/Mermaid ficam para o fim (.md final via mdTail).
   Roda: node tests/js/test_web51_stream_append.mjs */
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
check('mdTail exposto', typeof api.mdTail === 'function');
check('appendStreamText exposto', typeof api.appendStreamText === 'function');
check('looksLikePath exposto', typeof api.looksLikePath === 'function');
if (!api) process.exit(1);

/* ---- médula: mdTail deve casar com md() no prefixo estável ---------------- */
console.log('\n[1] mdTail casa com md() no prefixo estável');
const full = [
  '# Título',
  '',
  'Primeiro parágrafo com **negrito** e `código`.',
  '',
  '- item um',
  '- item dois',
  '',
  '```python',
  'def f(x):',
  '    return x + 1  # comentário',
  '```',
  '',
  'Texto depois do código.',
].join('\n');
const fullHtml = api.md(full, { stableTail: true });
const tail = api.mdTail(full);
const joined = (tail.prefix + tail.suffix).replace(/\n$/, '');
check('mdTail(texto completo) concatena no md() estável', joined === fullHtml || (tail.prefix + '\n' + tail.suffix) === fullHtml);
check('prefixo estável não-vazio', tail.prefix.length > 0);
check('prefixo casa com o início do HTML final', fullHtml.startsWith(tail.prefix.replace(/\n$/, '')));

/* streaming em 3 pedaços */
const p1 = full.slice(0, 40);
const p2 = full.slice(0, 140);
const p3 = full;
const t1 = api.mdTail(p1);
const t2 = api.mdTail(p2);
const t3 = api.mdTail(p3);
check('prefixo nunca encolhe ao longo do stream',
  t2.prefix.length >= t1.prefix.length && t3.prefix.length >= t2.prefix.length);
check('sufixo do fim == último bloco do HTML estável', fullHtml.endsWith(t3.suffix));

/* ---- append-only: nós antigos não são recriados ---------------------------- */
console.log('\n[2] append-only: o DOM antigo não é recriado a cada fragmento');
api.handleEvent({ type: 'text.started', messageID: 's51' });
api.handleEvent({ type: 'text.delta', messageID: 's51', delta: '# Título\n\nPrimeiro parágrafo.\n' });
flushRaf();
const slot = api.state.stream.s51;
check('slot criado', !!slot);
const firstAnswerChild = slot.answer.firstElementChild;
check('primeiro bloco renderizado', !!firstAnswerChild);
const heightBefore = slot.answer.childElementCount;

api.handleEvent({ type: 'text.delta', messageID: 's51', delta: '\nSegundo parágrafo com **negrito**.\n' });
flushRaf();
check('primeiro bloco continua o MESMO nó', slot.answer.firstElementChild === firstAnswerChild);
check('blocos só crescem', slot.answer.childElementCount >= heightBefore);

api.handleEvent({ type: 'text.delta', messageID: 's51', delta: '\n```python\nx = 1\n```\n' });
flushRaf();
check('bloco de código aparece', !!slot.answer.querySelector('pre.code'));
check('primeiro bloco continua intacto', slot.answer.firstElementChild === firstAnswerChild);

/* fim do turno: o HTML final é o md() completo (decorateRich) */
api.handleEvent({ type: 'text.ended', messageID: 's51', text: slot.text });
flushRaf();
check('depois do fim, o nó do bloco ainda existe (re-render final ok)', !!slot.answer.firstElementChild);

/* ---- custo: mdTail não re-realça o código inteiro a cada fragmento ------ */
console.log('\n[3] custo: código grande não é re-realçado a cada fragmento');
const codeLines = Array.from({ length: 80 }, (_, i) => `valor_${i} = ${i}  # linha ${i}`);
const big = 'Intro.\n\n```python\n' + codeLines.join('\n') + '\n```\n';
const t0 = Date.now();
let lastTail = null;
for (let n = 10; n <= codeLines.length; n += 10) {
  const partial = 'Intro.\n\n```python\n' + codeLines.slice(0, n).join('\n');
  lastTail = api.mdTail(partial);
}
const ms = Date.now() - t0;
check('mdTail em código aberto é barato (<200ms p/ 8 pedaços)', ms < 200);
check('prefixo do código aberto não-vazio', !!lastTail && lastTail.prefix.length > 0);

/* ---- looksLikePath preservado -------------------------------------------- */
console.log('\n[4] looksLikePath (referência de arquivo clicável)');
check('caminho de arquivo é reconhecido', api.looksLikePath('outputs-x/relatorio.md') === true);
check('texto comum não é caminho', api.looksLikePath('olá mundo') === false);


/* ---- parte 4 (14/12): sync NÃO re-renderiza por cima do streaming -------- */
console.log('\n[5] parte 4: sync reaproveita o append; fim renderiza 1 vez');
{
  // slot vivo: o sync com texto maior deve ACRESCENTAR, não recriar a resposta
  api.handleEvent({ type: 'text.delta', messageID: 'sync1', delta: 'Primeiro bloco.\n\n' });
  flushRaf();
  const slot2 = api.state.stream.sync1;
  const firstBefore = slot2.answer.firstElementChild;
  check('slot do sync criado com bloco', !!firstBefore);

  // (applySyncedMessages é interno: exercitamos pelo comportamento observável
  //  — appendStreamText com texto estendido não recria o primeiro nó)
  slot2.text += 'Segundo bloco via sync.\n';
  const mudou = api.appendStreamText(slot2);
  check('append via sync reporta mudança', mudou === true);
  check('primeiro nó continua o mesmo após o sync', slot2.answer.firstElementChild === firstBefore);
  check('fragmento sem mudança não reporta mudança', api.appendStreamText(slot2) === false);

  // text.ended: render final completo (com realce), uma única vez
  api.handleEvent({ type: 'text.ended', messageID: 'sync1' });
  flushRaf();
  check('após text.ended o HTML tem o bloco final', slot2.answer.textContent.includes('Segundo bloco via sync'));
  check('render final não fica em modo streaming', slot2._streamPrefix === undefined);
}

console.log(`\nRESULTADO: ${pass} passaram, ${fail} falharam`);
dom.window.close();
process.exit(fail === 0 ? 0 : 1);
