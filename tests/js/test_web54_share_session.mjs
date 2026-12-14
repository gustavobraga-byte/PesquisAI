/* web54 — compartilhamento SEMPRE da conversa aberta (jsdom).
   Regressão do relato do autor (14/12): com várias conversas, a janela de
   compartilhamento reaproveitava o catálogo da primeira conversa aberta e o
   envio era recusado nas demais. Agora trocar de sessão invalida o catálogo,
   a lista recarrega com o sid novo e o POST leva o sid da conversa aberta.
   Roda: node tests/js/test_web54_share_session.mjs */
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
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function until(fn, tries = 100) {
  for (let i = 0; i < tries; i++) {
    if (fn()) return true;
    await sleep(5);
  }
  return fn();
}

const CATALOG_A = {
  ok: true, locked: true,
  conversation: { available: true, sid: 's1', title: 'Conversa A', messages: 4 },
  outputs: [{ path: 'outputs-a/a.md', name: 'a.md', folder: 'outputs-a', size: 10, kind: 'file' }],
  memories: [{ path: 'vault/research/a.md', title: 'Nota A', type: 'research', updated: '', preview: '' }],
  scopedOutputs: ['outputs-a/a.md'],
  scopedMemories: ['vault/research/a.md'],
  scope: { start: 1, end: 2, folder: '', paths: [] },
};
const CATALOG_B = {
  ok: true, locked: true,
  conversation: { available: true, sid: 's2', title: 'Conversa B', messages: 3 },
  outputs: [{ path: 'outputs-b/b.md', name: 'b.md', folder: 'outputs-b', size: 20, kind: 'file' }],
  memories: [{ path: 'vault/research/b.md', title: 'Nota B', type: 'research', updated: '', preview: '' }],
  scopedOutputs: ['outputs-b/b.md'],
  scopedMemories: ['vault/research/b.md'],
  scope: { start: 3, end: 4, folder: '', paths: [] },
};

const catalogCalls = [];
const sent = [];
const reply = (body, status = 200) => ({ ok: status < 300, status, json: async () => body });
const fetchMock = async (url, opts = {}) => {
  const method = (opts.method || 'GET').toUpperCase();
  let body = null;
  if (opts.body) { try { body = JSON.parse(opts.body); } catch (e) { body = opts.body; } }
  if (url.includes('i18n.json')) return reply(I18N);
  if (url.includes('/bootstrap')) return reply({
    agents: [{ id: 'UFVAI' }], models: { models: [], providers: [] },
    sessions: [
      { id: 's1', title: 'Conversa A', updated: 2, directory: '/root' },
      { id: 's2', title: 'Conversa B', updated: 1, directory: '/root' },
    ],
    active: {}, commands: [], skills: [], engine: { version: 'test' }, locale: 'pt-BR',
    current: { id: 's1' },
  });
  if (url.includes('/commands')) return reply({ commands: [], skills: [] });
  if (url.includes('/share/catalog')) {
    const sid = new URL(url, 'http://localhost/').searchParams.get('sid');
    catalogCalls.push(sid);
    return reply(sid === 's2' ? CATALOG_B : sid === 's1' ? CATALOG_A : {
      ...CATALOG_A, conversation: { available: false, sid: '', title: '', messages: 0 },
      outputs: [], memories: [], scopedOutputs: [], scopedMemories: [],
    });
  }
  if (url.includes('/share') && method === 'POST') {
    sent.push({ route: 'share', body });
    return reply({
      ok: true,
      package: { slug: 's2', path: 'backups/compartilhamentos/s2', files: 1, bytes: 20 },
      share: { visibility: body.visibility, folderUrl: 'https://drive.google.com/drive/folders/F2',
        zipUrl: 'https://drive.google.com/file/d/Z2/view', zipId: 'Z2', emails: body.emails || [] },
      warnings: [],
    });
  }
  if (url.includes('/messages')) return reply({ messages: [] });
  if (url.includes('/usage')) return reply({ ok: true, used: 0, limit: 1000, percent: 0 });
  if (url.includes('/focus')) return reply({ ok: true, sid: 's1', source: 'web' });
  return reply({ ok: true });
};

const dom = new JSDOM(HTML, { url: 'http://localhost/', runScripts: 'outside-only' });
const { window: win } = dom;
win.fetch = fetchMock;
win.matchMedia = () => ({ matches: false, addEventListener() {}, addListener() {}, removeEventListener() {} });
win.requestAnimationFrame = () => 1;
const realSetTimeout = win.setTimeout.bind(win);
win.setTimeout = (fn, ms) => (ms >= 100 ? 1 : realSetTimeout(fn, ms));
win.setInterval = () => 1;
class EventSourceMock {
  constructor(url) { this.url = url; this.readyState = 1; setTimeout(() => this.onopen && this.onopen({}), 0); }
  close() { this.readyState = 2; }
}
win.EventSource = EventSourceMock;
try { win.localStorage.setItem('ufvai_web_lang', 'pt-BR'); } catch (e) {}
try { win.document.cookie = 'pesquisai_lang=pt-BR'; } catch (e) {}
try { Object.defineProperty(win.navigator, 'clipboard', { configurable: true, value: { writeText: async () => {} } }); }
catch (e) { win.navigator.clipboard = { writeText: async () => {} }; }

win.eval(APP);
const api = win.__ufvai;
const doc = win.document;
console.log('\n[0] boot com duas conversas');
check('window.__ufvai disponível', !!api);
if (!api) process.exit(1);
await until(() => api.state.sessionId === 's1' && doc.querySelectorAll('#sessions .session-item').length === 2);
check('boot abriu a conversa s1', api.state.sessionId === 's1');
check('duas conversas na barra', doc.querySelectorAll('#sessions .session-item').length === 2);

console.log('\n[1] compartilhar em A');
api.openShare();
await until(() => api.state.share && api.state.share.catalogSid === 's1');
check('catálogo carregado para s1', catalogCalls.includes('s1'));
check('lista mostra a.md (A)', doc.querySelector('#share-out-list').textContent.includes('a.md'));

console.log('\n[2] trocar para a conversa B');
const itemB = [...doc.querySelectorAll('#sessions .session-item')]
  .find((n) => (n.textContent || '').includes('Conversa B'));
check('item da conversa B existe', !!itemB);
itemB.click();
await until(() => api.state.sessionId === 's2');
check('conversa aberta agora é s2', api.state.sessionId === 's2');
check('troca de conversa descartou o catálogo antigo',
  !api.state.share || api.state.share.catalog === null);

console.log('\n[3] compartilhar em B (não pode herdar A)');
api.openShare();
await until(() => api.state.share && api.state.share.catalogSid === 's2');
check('catálogo recarregado para s2', catalogCalls.includes('s2'));
const listTxt = doc.querySelector('#share-out-list').textContent;
check('lista mostra b.md (B)', listTxt.includes('b.md'));
check('lista NÃO mostra a.md (A)', !listTxt.includes('a.md'));
check('memória de B listada', doc.querySelector('#share-mem-list').textContent.includes('Nota B'));
check('seleção padrão é só o escopo de B',
  api.state.share.outputs.has('outputs-b/b.md') && !api.state.share.outputs.has('outputs-a/a.md'));

console.log('\n[4] envio leva o sid da conversa aberta');
const anyone = doc.querySelector('input[name="share-vis"][value="anyone"]');
anyone.click();
const confirm = doc.querySelector('#share-confirm-public');
confirm.checked = true;
confirm.dispatchEvent(new win.Event('change', { bubbles: true }));
const data = await api.sendShare();
const post = sent.find((s) => s.route === 'share');
check('POST de compartilhamento feito', !!post);
check('POST leva sid=s2', !!post && post.body.sid === 's2');
check('POST leva só o output de B',
  !!post && Array.isArray(post.body.outputs)
  && post.body.outputs.length === 1 && post.body.outputs[0] === 'outputs-b/b.md');
check('resposta aplicada', !!data && data.ok === true);

console.log(`\nRESULTADO: ${pass} passaram, ${fail} falharam`);
process.exit(fail ? 1 : 0);
