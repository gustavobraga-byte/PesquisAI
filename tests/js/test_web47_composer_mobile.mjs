/* web47 — compositor no celular + correções de CSS da rolagem (estático).
   O jsdom não tem layout: valida a ESTRUTURA do compositor no HTML e as
   regras que o CSS entrega em telas pequenas (área de escrever em cima,
   ícones embaixo, alvos de 42px), além de `content-visibility` removido e
   `#jump-btn` sticky.
   Roda: node tests/js/test_web47_composer_mobile.mjs */
import fs from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const HTML = fs.readFileSync(path.join(HERE, '../../pesquisai/webui/index.html'), 'utf8');
const CSS = fs.readFileSync(path.join(HERE, '../../pesquisai/webui/app.css'), 'utf8');

let pass = 0, fail = 0;
const check = (label, cond) => {
  if (cond) { pass++; console.log('  ok  ' + label); }
  else { fail++; console.log('  FAIL ' + label); }
};

console.log('\n[1] estrutura do compositor (.composer-inner)');
const inner = HTML.match(/<div class="composer-inner">([\s\S]*?)<\/div>\s*<div class="status-line"/);
check('bloco .composer-inner localizado', !!inner);
const ids = inner
  ? [...inner[1].matchAll(/id="([^"]+)"/g)].map((m) => m[1])
  : [];
for (const id of ['input', 'voice-live-btn', 'fav-btn', 'attach-btn', 'file-input', 'send-btn', 'stop-btn']) {
  check(`#${id} está no compositor`, ids.includes(id));
}
check('textarea é o primeiro filho', ids[0] === 'input');

/* ---- regras de celular ---------------------------------------------------- */
console.log('\n[2] celular: escrever em cima, ícones embaixo');
const mobile = CSS.slice(CSS.indexOf('@media (max-width: 900px) {\n  .composer-inner {'));
check('bloco mobile do compositor existe', mobile.length > 0);
check('display:grid no celular', /\.composer-inner\s*\{[^}]*display:\s*grid/.test(mobile));
check('áreas: txt em cima, ícones embaixo',
  /grid-template-areas:\s*"txt txt txt txt txt"\s*"voice fav attach send stop"/.test(mobile));
check('#input em grid-area txt', /#input\s*\{[^}]*grid-area:\s*txt/.test(mobile));
check('anti-zoom iOS mantido (16px)', /#input\s*\{[^}]*font-size:\s*16px\s*!important/.test(mobile));
for (const id of ['voice-live-btn', 'fav-btn', 'attach-btn', 'send-btn', 'stop-btn']) {
  check(`#${id} tem área nomeada`, new RegExp(`#${id}\\s*\\{[^}]*grid-area:`).test(mobile));
}
check('touch targets de 42px (todos os botões)', mobile.includes('width: 42px; height: 42px'));
check('#file-input continua display:none', /#file-input\s*\{[^}]*display:\s*none\s*!important/.test(mobile));
check('.fav-menu não colide com o textarea', /\.fav-menu\s*\{[^}]*bottom:\s*calc\(100% \+ 6px\)/.test(mobile));

console.log('\n[3] correções que sustentam a rolagem');
check('content-visibility REMOVIDO de .answer',
  !/\.answer\s*\{[^}]*content-visibility/.test(CSS));
check('#jump-btn sticky (não absolute)',
  /\.jump-btn\s*\{[^}]*position:\s*sticky/.test(CSS));
check('#jump-btn[hidden] continua oculto (visibility, sem mudar a altura)',
  /\.jump-btn\[hidden\]\s*\{[^}]*visibility:\s*hidden\s*!important/.test(CSS));

console.log(`\nRESULTADO: ${pass} passaram, ${fail} falharam`);
process.exit(fail === 0 ? 0 : 1);
