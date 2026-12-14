/* web49 — compartilhar: ícone Android + janela de carregamento → link;
   receber na barra superior; alvos de toque no celular (v0.7.13).
   Valida com fetch mockado: botão compartilhar com SVG de nós, botão
   receber visível, envio fecha a janela de seleção e abre o carregamento
   (spinner/etapa/tempo), e ao concluir mostra o link real + instruções;
   erro volta para a seleção. CSS: rodapé fixo e alvos de 44–52px no celular.
   Roda: node tests/js/test_web49_share_link_ui.mjs */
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
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function until(fn, tries = 80) {
  for (let i = 0; i < tries; i++) {
    if (fn()) return true;
    await sleep(5);
  }
  return fn();
}

const dom = new JSDOM(HTML, { url: 'http://localhost/', runScripts: 'outside-only' });
const { window: win } = dom;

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
  if (url.includes('/share/catalog')) return reply({
    ok: true, root: '/x',
    conversation: { available: true, sid: 'ses_1', title: 'Sessão teste', messages: 3 },
    outputs: [{ path: 'outputs-x/a.md', name: 'a.md', folder: 'outputs-x', size: 10 }],
    memories: [{ path: 'vault/research/x.md', title: 'Nota X', type: 'research', updated: '2026-12-10', preview: 'p' }],
    scopedOutputs: ['outputs-x/a.md'],
    scopedMemories: ['vault/research/x.md'],
    scope: { start: 1, end: 2, folder: 'outputs-x', paths: [] },
  });
  if (url.includes('/share') && method === 'POST') {
    sent.push({ route: 'share', body });
    if (body && body.visibility === 'email' && (body.emails || []).includes('falha@x.com')) {
      return reply({ ok: false, error: 'Drive indisponível (simulado)' }, 502);
    }
    return reply({
      ok: true,
      package: { slug: 's1', path: 'backups/compartilhamentos/s1', files: 2, bytes: 100 },
      share: {
        visibility: body.visibility,
        folderUrl: 'https://drive.google.com/drive/folders/F1',
        zipUrl: 'https://drive.google.com/file/d/Z1/view', zipId: 'Z1',
        emails: body.emails || [],
      },
      message: '2. Cole o link do arquivo pacote.zip: https://drive.google.com/file/d/Z1/view',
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
try { Object.defineProperty(win.navigator, 'clipboard', { configurable: true, value: { writeText: async () => {} } }); } catch (e) {}

win.eval(APP);
const api = win.__ufvai;
const doc = win.document;
console.log('\n[0] carregamento');
check('window.__ufvai disponível', !!api);
check('funções da janela do link expostas',
  typeof api.shareOpenLoading === 'function' && typeof api.shareOpenLinkResult === 'function');
if (!api) process.exit(1);
api.state.sessionId = 'ses_1';

/* ---- barra superior: ícone Android + receber ------------------------------ */
console.log('\n[1] barra superior: ícone de compartilhar (Android) + receber');
const shareBtn = doc.querySelector('#share-btn');
check('botão compartilhar existe', !!shareBtn);
const svg = shareBtn ? shareBtn.querySelector('svg.share-icon') : null;
check('ícone SVG de compartilhamento presente', !!svg);
check('ícone tem 3 círculos (nós)', !!svg && svg.querySelectorAll('circle').length === 3);
check('botão compartilhar é ícone nu (sem caixa/rótulo)', !!shareBtn && shareBtn.classList.contains('bare-top-btn') && !shareBtn.querySelector('.lb-text'));
check('ícone tem as linhas que ligam os nós', !!svg && svg.querySelectorAll('path').length >= 1);
check('ícone NÃO é o glifo antigo (⇪)', !!shareBtn && !shareBtn.textContent.includes('⇪'));
const receiveBtn = doc.querySelector('#receive-btn-top');
check('botão RECEBER existe na barra superior', !!receiveBtn);
check('botão receber é ícone nu (sem caixa/rótulo)', !!receiveBtn && receiveBtn.classList.contains('bare-top-btn') && !receiveBtn.querySelector('.lb-text') && !!receiveBtn.querySelector('svg.receive-icon'));
if (receiveBtn) receiveBtn.click();
check('clicar em receber abre o modal de recebimento', doc.querySelector('#receive-modal').hidden === false);
doc.querySelector('#receive-modal').hidden = true;

/* ---- fluxo: seleção fecha -> carregamento -> link pronto ------------------- */
console.log('\n[2] fluxo do link: fecha a seleção, carrega, mostra o link');
api.openShare();
await until(() => (api.state.share && api.state.share.catalog));
const sh = api.shareStateInit();
sh.outputs = new Set(['outputs-x/a.md']);
doc.querySelector('input[name="share-vis"][value="anyone"]').click();
doc.querySelector('#share-confirm-public').checked = true;
sent.length = 0;

const pending = api.sendShare();
// logo após enviar: seleção fecha e a janela de carregamento abre
await until(() => !doc.querySelector('#share-loading-modal').hidden === false
  || doc.querySelector('#share-loading-modal').hidden === false, 5);
check('janela de carregamento abriu', doc.querySelector('#share-loading-modal').hidden === false);
check('janela de seleção fechou', doc.querySelector('#share-modal').hidden === true);
check('spinner visível durante o envio', !!doc.querySelector('.share-spinner'));
check('etapa de carregamento presente', doc.querySelector('#share-loading-step').textContent.trim().length > 0);
check('título é "Gerando o link…"', doc.querySelector('#share-link-title').textContent.includes('Gerando o link'));

const data = await pending;
check('envio concluiu', !!data && !!data.share);
check('POST /share foi chamado', sent.some((s) => s.route === 'share'));
check('link real exibido na janela', doc.querySelector('#share-link-box').textContent.includes('drive.google.com/file/d/Z1/view'));
check('link da pasta exibido', doc.querySelector('#share-link-folder').textContent.includes('/drive/folders/F1'));
check('mensagem com instruções exibida',
  doc.querySelector('#share-link-message').value.includes('Cole o link do arquivo pacote.zip:'));
check('vista de carregamento oculta ao concluir', doc.querySelector('#share-loading-view').hidden === true);
check('vista do link visível ao concluir', doc.querySelector('#share-link-view').hidden === false);
check('título vira "Link pronto!"', doc.querySelector('#share-link-title').textContent.includes('Link pronto'));

doc.querySelector('#share-link-done').click();
check('OK fecha a janela do link', doc.querySelector('#share-loading-modal').hidden === true);

/* ---- erro volta para a janela de seleção ----------------------------------- */
console.log('\n[3] erro: volta para a seleção');
api.openShare();
await until(() => (api.state.share && api.state.share.catalog));
doc.querySelector('input[name="share-vis"][value="email"]').click();
doc.querySelector('#share-emails').value = 'falha@x.com';
const failed = await api.sendShare();
check('envio com erro retorna null', failed === null);
check('janela de seleção reabre após o erro', doc.querySelector('#share-modal').hidden === false);
check('janela do link fecha após o erro', doc.querySelector('#share-loading-modal').hidden === true);

/* ---- CSS: alvos de toque no celular ---------------------------------------- */
console.log('\n[4] celular: rodapé fixo e alvos grandes');
const mobile = CSS.slice(CSS.indexOf('@media (max-width: 900px) {\n  .modal-foot {'));
check('bloco mobile dos modais existe', mobile.length > 0);
check('rodapé do modal é sticky/fixo embaixo', /\.modal-foot\s*\{[^}]*position:\s*sticky[^}]*bottom:\s*0/.test(mobile));
check('botões do rodapé com 52px de altura', /\.modal-foot \.btn\s*\{[^}]*min-height:\s*52px/.test(mobile));
check('linhas de itens com 52px (toque)', /\.share-row\s*\{[^}]*min-height:\s*52px/.test(mobile));
check('checkboxes de 24px no celular', /\.share-row input\[type="checkbox"\]\s*\{[^}]*width:\s*24px/.test(mobile));
check('botões da barra superior com 44px', /\.top-actions \.icon-btn\s*\{[^}]*width:\s*44px[^}]*height:\s*44px/.test(mobile));
check('spinner definido', /\.share-spinner\s*\{/.test(CSS) && CSS.includes('@keyframes share-spin'));
check('barra de progresso definida', /\.share-progress\s*\{/.test(CSS));

console.log(`\nRESULTADO: ${pass} passaram, ${fail} falharam`);
dom.window.close();
process.exit(fail === 0 ? 0 : 1);
