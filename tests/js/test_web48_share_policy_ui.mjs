/* web48 — política de modelo (Ajustes) + compartilhar/receber (jsdom).
   Valida com fetch mockado: sequência visível com padrão/efetivo/fallback,
   tornar padrão, salvar (mode user) e voltar ao automático; modal de
   compartilhamento com a escolha OBRIGATÓRIA e-mail × link público (com
   confirmação), envio, recebimento por link e revogação.
   Roda: node tests/js/test_web48_share_policy_ui.mjs */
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
async function until(fn, tries = 60) {
  for (let i = 0; i < tries; i++) {
    if (fn()) return true;
    await sleep(5);
  }
  return fn();
}

const dom = new JSDOM(HTML, { url: 'http://localhost/', runScripts: 'outside-only' });
const { window: win } = dom;

const POLICY_AUTO = {
  ok: true, mode: 'auto', default: 'opencode/big-pickle',
  chain: ['opencode/big-pickle', 'google/gemini-flash-lite-latest'],
  effective: 'opencode/big-pickle', missing: [],
  candidates: [
    { id: 'opencode/big-pickle', provider: 'opencode', name: 'Big Pickle', available: true, free: true, inChain: true },
    { id: 'google/gemini-flash-lite-latest', provider: 'google', name: 'Gemini Flash-Lite Latest', available: true, free: true, inChain: true },
    { id: 'opencode/flint-v1.1-free', provider: 'opencode', name: 'Flint 1.1 Free', available: true, free: true, inChain: false },
    { id: 'openai/gpt-pago', provider: 'openai', name: 'GPT Pago', available: true, free: false, inChain: false },
  ],
  limits: { maxChain: 8 },
};
const CATALOG = {
  ok: true, root: '/x', locked: true,
  conversation: { available: true, sid: 'ses_1', title: 'Sessão teste', messages: 3 },
  outputs: [{ path: 'outputs-x/a.md', name: 'a.md', folder: 'outputs-x', size: 1234, kind: 'file' }],
  memories: [{ path: 'vault/research/x.md', title: 'Nota X', type: 'research', updated: '2026-12-10', preview: 'prévia da nota' }],
  // 14/12: o servidor devolve APENAS o escopo; o catálogo global não existe mais
  scopedOutputs: ['outputs-x/a.md'],
  scopedMemories: ['vault/research/x.md'],
  scope: { start: 1, end: 2, folder: '', paths: [] },
};
const sent = [];
const fetchMock = async (url, opts = {}) => {
  const method = (opts.method || 'GET').toUpperCase();
  let body = null;
  if (opts.body) { try { body = JSON.parse(opts.body); } catch (e) { body = opts.body; } }
  const reply = (b, status = 200) => ({ ok: status < 300, status, json: async () => b });
  if (url.includes('i18n.json')) return reply(I18N);
  if (url.includes('/bootstrap')) return reply({
    agents: [], models: [], sessions: [], active: {}, commands: [], skills: [],
    engine: {}, locale: 'pt-BR',
  });
  if (url.includes('/model-policy')) {
    if (method === 'POST') {
      sent.push({ route: 'model-policy', body });
      if (body && body.mode === 'user') {
        return reply({ ...POLICY_AUTO, mode: 'user', default: body.default, chain: body.chain, effective: body.chain[0] });
      }
      return reply(POLICY_AUTO);
    }
    return reply(POLICY_AUTO);
  }
  if (url.includes('/share/catalog')) return reply(CATALOG);
  if (url.includes('/share/receive')) {
    sent.push({ route: 'receive', body });
    return reply({
      ok: true, slug: 'compartilhado-x', source: { kind: 'drive-link', id: 'ID1' },
      imported: {
        conversation: 'backups/recebidos/compartilhado-x/conversa.md',
        outputs: ['backups/recebidos/compartilhado-x/outputs/outputs-x/a.md'],
        memories: ['vault/inbox/recebido-compartilhado-x/x.md'],
      },
      warnings: [],
    });
  }
  if (url.includes('/share/revoke')) {
    sent.push({ route: 'revoke', body });
    return reply({ ok: true, revoked: 1 });
  }
  if (url.includes('/share/list')) return reply({
    ok: true,
    packages: [{ slug: 's1', path: 'backups/compartilhamentos/s1', created: '2026-12-13T20:00:00Z',
      visibility: 'anyone', emails: [], folderUrl: 'https://drive.google.com/drive/folders/F1',
      zipUrl: 'https://drive.google.com/file/d/Z1/view', files: 2, bytes: 100 }],
  });
  if (url.includes('/share') && method === 'POST') {
    sent.push({ route: 'share', body });
    if (body && body.visibility === 'anyone' && body.confirmPublic !== true) {
      return reply({ ok: false, error: 'Confirme que o link se tornará público antes de compartilhar.' }, 400);
    }
    return reply({
      ok: true,
      package: { slug: 's1', path: 'backups/compartilhamentos/s1', files: 2, bytes: 100 },
      share: { visibility: body.visibility, folderUrl: 'https://drive.google.com/drive/folders/F1',
        zipUrl: 'https://drive.google.com/file/d/Z1/view', zipId: 'Z1', emails: body.emails || [] },
      warnings: [],
    });
  }
  if (url.includes('/explorer?')) return reply({ items: [], error: '' });
  return reply({ ok: true });
};

class EventSourceMock {
  constructor(url) { this.url = url; this.readyState = 1; setTimeout(() => this.onopen && this.onopen({}), 0); }
  close() { this.readyState = 2; }
}
win.EventSource = EventSourceMock;
win.fetch = fetchMock;
win.matchMedia = () => ({ matches: false, addEventListener(){}, addListener(){}, removeEventListener(){} });
win.requestAnimationFrame = () => 1;
const realSetTimeout = win.setTimeout.bind(win);
win.setTimeout = (fn, ms) => (ms >= 100 ? 1 : realSetTimeout(fn, ms));
win.setInterval = () => 1;
try { win.localStorage.setItem('ufvai_web_lang', 'pt-BR'); } catch (e) {}
try { win.document.cookie = 'pesquisai_lang=pt-BR'; } catch (e) {}
try { Object.defineProperty(win.navigator, 'clipboard', { configurable: true, value: { writeText: async () => {} } }); } catch (e) { win.navigator.clipboard = { writeText: async () => {} }; }

win.eval(APP);
const api = win.__ufvai;
const doc = win.document;
console.log('\n[0] carregamento');
check('window.__ufvai disponível', !!api);
check('funções da política expostas', typeof api.loadModelPolicy === 'function' && typeof api.saveModelPolicy === 'function');
check('funções de compartilhamento expostas', typeof api.openShare === 'function' && typeof api.receiveShare === 'function');
if (!api) process.exit(1);
api.state.sessionId = 'ses_1';

/* ---- política de modelo ---------------------------------------------------- */
console.log('\n[1] política de modelo: sequência visível e editável');
const data = await api.loadModelPolicy(true);
check('cadeia automática começa no Big Pickle', !!data && data.chain[0] === 'opencode/big-pickle');
check('2º lugar é o Gemini Flash-Lite', !!data && data.chain[1] === 'google/gemini-flash-lite-latest');

const box = doc.createElement('div');
doc.body.appendChild(box);
api.renderModelPolicySection(box);
// o dicionário i18n carrega de forma assíncrona no boot — espera assentar
await until(() => { api.renderModelPolicySection(box); return box.textContent.includes('será usado agora'); }, 100);
check('sequência renderizada com posições', box.textContent.includes('1') && box.textContent.includes('2'));
check('nome do Big Pickle visível', box.textContent.includes('Big Pickle'));
check('selo de padrão visível', box.textContent.includes('padrão') || box.textContent.includes('default'));
check('selo de efetivo visível', box.textContent.includes('será usado agora') || box.textContent.includes('used now'));
const addSel = box.querySelector('#mp-add-select');
check('seletor de adicionar existe', !!addSel);
check('modelo PAGO não pode ser adicionado',
  !!addSel && ![...addSel.options].some((o) => o.value === 'openai/gpt-pago'));
check('modelo gratuito disponível pode ser adicionado',
  !!addSel && [...addSel.options].some((o) => o.value === 'opencode/flint-v1.1-free'));

const starBtn = [...box.querySelectorAll('button')].find((b) => b.textContent === '★');
check('botão "tornar padrão" existe no 2º item', !!starBtn);
if (starBtn) starBtn.click();
check('draft virou user com o Gemini no topo',
  api.state.modelPolicy.draft.mode === 'user'
  && api.state.modelPolicy.draft.chain[0] === 'google/gemini-flash-lite-latest');

sent.length = 0;
await api.saveModelPolicy(false);
const savePost = sent.find((s) => s.route === 'model-policy');
check('salvar envia mode=user com default+chain',
  !!savePost && savePost.body.mode === 'user'
  && savePost.body.default === 'google/gemini-flash-lite-latest'
  && Array.isArray(savePost.body.chain));

sent.length = 0;
await api.saveModelPolicy(true);
const autoPost = sent.find((s) => s.route === 'model-policy');
check('voltar ao automático envia mode=auto', !!autoPost && autoPost.body.mode === 'auto');

/* ---- compartilhar: catálogo + escolha obrigatória de visibilidade ------- */
console.log('\n[2] compartilhamento: itens e visibilidade');
api.openShare();
await until(() => (api.state.share && api.state.share.catalog));
check('modal de compartilhamento aberto', doc.querySelector('#share-modal').hidden === false);
check('conversa atual listada', doc.querySelector('#share-conv-row').textContent.includes('Sessão teste'));
check('output do catálogo listado', doc.querySelector('#share-out-list').textContent.includes('a.md'));
check('memória do catálogo listada', doc.querySelector('#share-mem-list').textContent.includes('Nota X'));

const outCb = doc.querySelector('#share-out-list input[type="checkbox"]');
outCb.checked = true;
outCb.dispatchEvent(new win.Event('change', { bubbles: true }));
check('output marcado na seleção', api.state.share.outputs.has('outputs-x/a.md'));

const anyoneRadio = doc.querySelector('input[name="share-vis"][value="anyone"]');
anyoneRadio.click();
check('bloco público visível', doc.querySelector('#share-public-block').hidden === false);
check('aviso de link público presente', /PUBLIC|PÚBLICO/.test(doc.querySelector('#share-public-block').textContent));
check('enviar BLOQUEADO sem confirmar o link público', doc.querySelector('#share-send').disabled === true);
sent.length = 0;
const blocked = await api.sendShare();
check('sendShare recusa sem confirmação', blocked === null && !sent.some((s) => s.route === 'share'));

const confirmBox = doc.querySelector('#share-confirm-public');
confirmBox.checked = true;
confirmBox.dispatchEvent(new win.Event('change', { bubbles: true }));
check('enviar liberado após confirmar', doc.querySelector('#share-send').disabled === false);
const anyoneSent = await api.sendShare();
const anyonePost = sent.find((s) => s.route === 'share');
check('POST /share com visibility=anyone',
  !!anyoneSent && !!anyonePost && anyonePost.body.visibility === 'anyone' && anyonePost.body.confirmPublic === true);
check('resultado mostra o link do .zip', doc.querySelector('#share-result').textContent.includes('drive.google.com/file/d/Z1'));

/* ---- compartilhar por e-mail --------------------------------------------- */
console.log('\n[3] compartilhamento por e-mail');
doc.querySelector('input[name="share-vis"][value="email"]').click();
check('bloco de e-mail visível', doc.querySelector('#share-email-block').hidden === false);
doc.querySelector('#share-emails').value = '';
sent.length = 0;
check('sem e-mail: envio recusado', (await api.sendShare()) === null && !sent.some((s) => s.route === 'share'));
doc.querySelector('#share-emails').value = 'destinatario@ufv.br';
await api.sendShare();
const emailPost = sent.find((s) => s.route === 'share');
check('POST /share com e-mail validado',
  !!emailPost && emailPost.body.visibility === 'email' && emailPost.body.emails.includes('destinatario@ufv.br'));

/* ---- receber por link ------------------------------------------------------ */
console.log('\n[4] receber compartilhamento');
api.openReceive();
doc.querySelector('#receive-link').value = 'https://drive.google.com/file/d/Z1/view?usp=sharing';
sent.length = 0;
await api.receiveShare();
const recvPost = sent.find((s) => s.route === 'receive');
check('POST /share/receive com o link', !!recvPost && !!recvPost.body.link);
check('resultado mostra a conversa importada',
  doc.querySelector('#receive-result').textContent.includes('conversa.md'));
check('resultado mostra a memória importada',
  doc.querySelector('#receive-result').textContent.includes('recebido-compartilhado-x'));

/* ---- meus compartilhamentos + revogar -------------------------------------- */
console.log('\n[5] meus compartilhamentos e revogação');
await api.openMyShares();
await until(() => doc.querySelector('#shares-list').textContent.includes('s1'));
check('pacote listado', doc.querySelector('#shares-list').textContent.includes('backups/compartilhamentos/s1'));
const revokeBtn = [...doc.querySelectorAll('#shares-list button')].find((b) => b.textContent.includes('Revogar'));
check('botão revogar presente', !!revokeBtn);
sent.length = 0;
if (revokeBtn) revokeBtn.click();
await until(() => !doc.querySelector('#ask-modal').hidden);
doc.querySelector('#ask-ok').click();
await until(() => sent.some((s) => s.route === 'revoke'));
const revokePost = sent.find((s) => s.route === 'revoke');
check('POST /share/revoke com o caminho', !!revokePost && revokePost.body.path === 'backups/compartilhamentos/s1');


/* ---- escopo TRAVADO na conversa (14/12) ---------------------------------- */
console.log('\n[6] escopo travado: só o que esta conversa gerou');
{
  const sh = api.shareStateInit();
  // o servidor já devolve apenas o escopo; o catálogo global nem chega aqui
  sh.catalog = {
    ok: true,
    locked: true,
    conversation: { available: true, sid: 'ses_1', title: 'Sessão teste', messages: 3 },
    outputs: [
      { path: 'outputs-x/a.md', name: 'a.md', folder: 'outputs-x', size: 10 },
    ],
    memories: [
      { path: 'vault/research/x.md', title: 'Nota X', type: 'research', updated: '2026-12-10', preview: 'p' },
    ],
    scopedOutputs: ['outputs-x/a.md'],
    scopedMemories: ['vault/research/x.md'],
    scope: { start: 1, end: 2, folder: '', paths: [] },
  };
  api.shareScopedFromCatalog(sh.catalog);
  api.shareDefaultSelection(sh.catalog);
  api.renderShareLists();

  const outList = doc.querySelector('#share-out-list');
  const memList = doc.querySelector('#share-mem-list');
  check('não existe mais "ver tudo"', !doc.querySelector('#share-showall-out') && !doc.querySelector('#share-showall-mem'));
  check('lista de outputs = escopo', outList.textContent.includes('a.md'));
  check('lista de memórias = escopo', memList.textContent.includes('Nota X'));
  check('pré-seleção marca o output da conversa', sh.outputs.has('outputs-x/a.md') && sh.outputs.size === 1);
  check('pré-seleção marca a memória da conversa', sh.memories.has('vault/research/x.md') && sh.memories.size === 1);
  const outCb = outList.querySelector('input[type="checkbox"]');
  check('checkbox do item da conversa vem marcado', !!outCb && outCb.checked === true);
  check('etiqueta "desta conversa" visível', outList.textContent.includes('desta conversa') || outList.textContent.includes('from this conversation'));
  check('contador de selecionados = 1', doc.querySelector('#share-out-count').textContent === '1');

  // item que não é da conversa, se aparecesse no catálogo, é filtrado
  sh.catalog.outputs.push({ path: 'outputs-y/z.md', name: 'z.md', folder: 'outputs-y', size: 20 });
  api.renderShareLists();
  check('output de outra sessão não aparece', !doc.querySelector('#share-out-list').textContent.includes('z.md'));

  // selecionar tudo marca só o que está visível (escopo)
  doc.querySelector('#share-out-all').click();
  check('selecionar tudo marca só o escopo', sh.outputs.size === 1 && sh.outputs.has('outputs-x/a.md'));
  doc.querySelector('#share-out-none').click();
  check('limpar esvazia a seleção', sh.outputs.size === 0);
  doc.querySelector('#share-mem-all').click();
  check('selecionar tudo (memórias) marca o escopo', sh.memories.has('vault/research/x.md'));

  // escopo vazio: aviso no lugar da lista
  sh.catalog = {
    ok: true, locked: true,
    conversation: { available: true, sid: 'ses_1', title: 'Sessão teste', messages: 1 },
    outputs: [], memories: [], scopedOutputs: [], scopedMemories: [],
    scope: { start: 0, end: 0, folder: '', paths: [] },
  };
  api.shareScopedFromCatalog(sh.catalog);
  api.shareDefaultSelection(sh.catalog);
  api.renderShareLists();
  check('escopo vazio avisa que nada foi gerado',
    doc.querySelector('#share-out-list').textContent.length > 10
    && !doc.querySelector('#share-out-list').querySelector('input[type="checkbox"]'));

  // resultado: mensagem com o link real
  api.renderShareResult({
    package: { path: 'backups/compartilhamentos/s1' },
    share: { folderUrl: 'https://drive.google.com/drive/folders/F1', zipUrl: 'https://drive.google.com/file/d/Z1/view' },
    message: '2. Cole o link do arquivo pacote.zip: https://drive.google.com/file/d/Z1/view',
  });
  const msgArea = doc.querySelector('#share-message');
  check('mensagem com o link real é exibida', !!msgArea && msgArea.value.includes('https://drive.google.com/file/d/Z1/view'));
  check('bloco da mensagem visível', doc.querySelector('#share-message-block').hidden === false);
}

console.log(`\nRESULTADO: ${pass} passaram, ${fail} falharam`);
dom.window.close();
process.exit(fail === 0 ? 0 : 1);
