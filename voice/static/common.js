/* UFVAI Voz — componentes compartilhados: header, tema, ícones, base path.
   --------------------------------------------------------------------------
   HEADER: segue o padrão do wrapper do UFVAI (pesquisai/index.html → #topbar):
   logo em duas cores (Syne), tag, status com ponto pulsando, .tb-icons com o
   #theme-toggle, .sep e .tb-btn.

   TEMA: sincronizado com o UFVAI. Precedência IDÊNTICA à do wrapper:
   cookie `pesquisai_theme` → localStorage `pesquisai_theme` → chave legada da
   voz → padrão escuro (`pesquisai`). A troca é BINÁRIA (claro ↔ escuro), como
   no UFVAI, grava cookie + localStorage e é refletida AO VIVO nas duas
   direções (evento `storage`, `postMessage` e `visibilitychange`). */
(function () {
  const BASE = location.pathname.startsWith('/voz') ? '/voz' : '';
  window.ufvaiVoiceBase = BASE;

  // ── Tema ────────────────────────────────────────────────────────────
  const THEME_COOKIE = 'pesquisai_theme';        // valor resolvido (wrapper)
  const THEME_CHOICE = 'pesquisai_theme_choice'; // escolha do WebUI
  const LEGACY_KEY = 'ufvai_voice_theme';        // voz antiga (light/dark)
  const DARK = 'pesquisai';
  const LIGHT = 'pesquisai-light';

  function isTheme(v) { return v === DARK || v === LIGHT; }

  function readCookie(name) {
    try {
      const m = document.cookie.match(new RegExp('(?:^| )' + name + '=([^;]+)'));
      return m ? decodeURIComponent(m[1]) : '';
    } catch (e) { return ''; }
  }

  // Mesma ordem de precedência do anti-flash do wrapper.
  function readStored() {
    const c = readCookie(THEME_COOKIE);
    if (isTheme(c)) return c;
    let ls = '';
    try { ls = localStorage.getItem(THEME_COOKIE) || ''; } catch (e) {}
    if (isTheme(ls)) return ls;
    let legacy = '';
    try { legacy = localStorage.getItem(LEGACY_KEY) || ''; } catch (e) {}
    if (legacy === 'light') return LIGHT;
    if (legacy === 'dark') return DARK;
    return '';
  }

  function currentTheme() {
    return readStored() || DARK;   // padrão do wrapper é o escuro
  }

  // ── Ícones SVG ──────────────────────────────────────────────────────
  const ICONS = {
    // Ondas sonoras (mesmo gesto visual das ondas do microfone)
    wavesLogo: `<svg viewBox="0 0 34 28" fill="none" xmlns="http://www.w3.org/2000/svg">
      <g stroke="currentColor" stroke-width="2.6" stroke-linecap="round">
        <path d="M4 11v6"/><path d="M10 6v16"/><path d="M16 2v24"/>
        <path d="M22 7v14"/><path d="M28 11v6"/>
      </g></svg>`,
    spark: `<svg viewBox="0 0 48 48" fill="none" xmlns="http://www.w3.org/2000/svg">
      <path d="M24 5c1.6 9.8 5.2 13.4 15 15-9.8 1.6-13.4 5.2-15 15-1.6-9.8-5.2-13.4-15-15 9.8-1.6 13.4-5.2 15-15Z"
        fill="currentColor" opacity=".9"/>
      <path d="M38 30c.6 3.4 1.8 4.6 5.2 5.2-3.4.6-4.6 1.8-5.2 5.2-.6-3.4-1.8-4.6-5.2-5.2 3.4-.6 4.6-1.8 5.2-5.2Z"
        fill="currentColor" opacity=".55"/></svg>`,
    chip: `<svg viewBox="0 0 48 48" fill="none" xmlns="http://www.w3.org/2000/svg">
      <rect x="11" y="11" width="26" height="26" rx="5" stroke="currentColor" stroke-width="2.2"/>
      <rect x="19" y="19" width="10" height="10" rx="2" stroke="currentColor" stroke-width="2"/>
      <path d="M17 11V6M24 11V6M31 11V6M17 42v-5M24 42v-5M31 42v-5M11 17H6M11 24H6M11 31H6M42 17h-5M42 24h-5M42 31h-5"
        stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>`,
    mic: `<svg viewBox="0 0 48 48" fill="none" xmlns="http://www.w3.org/2000/svg">
      <rect x="18" y="7" width="12" height="24" rx="6" fill="currentColor"/>
      <path d="M12 23a12 12 0 0 0 24 0M24 35v6M18 41h12" stroke="currentColor" stroke-width="2.5" stroke-linecap="round"/></svg>`,
    micOff: `<svg viewBox="0 0 48 48" fill="none" xmlns="http://www.w3.org/2000/svg">
      <rect x="18" y="7" width="12" height="24" rx="6" fill="currentColor" opacity=".55"/>
      <path d="M12 23a12 12 0 0 0 24 0M24 35v6M18 41h12" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" opacity=".55"/>
      <path d="M8 8l32 32" stroke="currentColor" stroke-width="3" stroke-linecap="round"/></svg>`,
    speaker: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
      <path d="M4 9v6h4l5 4V5L8 9H4Z"/><path d="M16.5 8.5a5 5 0 0 1 0 7"/><path d="M19 6a8.5 8.5 0 0 1 0 12"/></svg>`,
    speakerOff: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
      <path d="M4 9v6h4l5 4V5L8 9H4Z"/><path d="M17 9.5l5 5M22 9.5l-5 5"/></svg>`,
    restart: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
      <path d="M3 12a9 9 0 1 0 3-6.7"/><path d="M3 4v5h5"/></svg>`,
    copy: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
      <rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V5a2 2 0 0 1 2-2h8"/></svg>`,
    edit: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
      <path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z"/></svg>`,
    send: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
      <path d="M22 2 11 13"/><path d="M22 2 15 22l-4-9-9-4Z"/></svg>`,
    external: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
      <path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><path d="M15 3h6v6"/><path d="M10 14 21 3"/></svg>`,
    trash: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
      <path d="M3 6h18"/><path d="M8 6V4a1 1 0 0 1 1-1h6a1 1 0 0 1 1 1v2"/>
      <path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/></svg>`,
    swap: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
      <path d="M7 4 3 8l4 4"/><path d="M3 8h14"/><path d="M17 20l4-4-4-4"/><path d="M21 16H7"/></svg>`,
    // Ícone de tema IDÊNTICO ao do wrapper do UFVAI (sempre um sol; no tema
    // claro o círculo é preenchido e o botão fica âmbar — ver ufvai.css).
    // Ajustes da conversa — mesmo gesto de "sliders" usado em painéis de
    // configuração. Os círculos usam style inline porque a regra CSS global
    // `.tb-icon svg { fill:none }` sobrescreve atributos de apresentação.
    settings: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
      <path d="M4 7h16M4 12h16M4 17h16"/>
      <circle cx="9" cy="7" r="2.3" style="fill:var(--panel);stroke:currentColor"/>
      <circle cx="15" cy="12" r="2.3" style="fill:var(--panel);stroke:currentColor"/>
      <circle cx="8" cy="17" r="2.3" style="fill:var(--panel);stroke:currentColor"/></svg>`,
    themeSun: `<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="5"/><path d="M12 1v2M12 21v2M4.22 4.22l1.42 1.42M18.36 18.36l1.42 1.42M1 12h2M21 12h2M4.22 19.78l1.42-1.42M18.36 5.64l1.42-1.42"/></svg>`,
    sun: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round">
      <circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg>`,
    moon: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
      <path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8Z"/></svg>`,
    arrow: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
      <path d="M15 18l-6-6 6-6"/></svg>`,
    check: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
      <path d="M20 6 9 17l-5-5"/></svg>`,
    warn: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
      <path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0Z"/>
      <path d="M12 9v4M12 17h.01"/></svg>`
  };
  window.ufvaiIcon = name => ICONS[name] || '';

  // ── pintura do tema ─────────────────────────────────────────────────
  function paint(theme) {
    const root = document.documentElement;
    root.setAttribute('data-theme', theme);
    root.setAttribute('data-theme-choice', theme);
    root.style.colorScheme = theme === LIGHT ? 'light' : 'dark';
    // paridade com o wrapper: classe .theme-light no <html>
    root.classList.toggle('theme-light', theme === LIGHT);
    try {
      const meta = document.querySelector('meta[name="theme-color"]');
      if (meta) meta.setAttribute('content', theme === LIGHT ? '#f5f6f7' : '#141c24');
    } catch (e) {}
    const btn = document.getElementById('theme-toggle');
    if (btn) {
      btn.dataset.theme = theme;
      btn.setAttribute('aria-label', theme === LIGHT ? 'Ativar tema escuro' : 'Ativar tema claro');
      btn.setAttribute('title', theme === LIGHT
        ? 'Tema claro — clique para o escuro' : 'Tema escuro — clique para o claro');
    }
    return theme;
  }

  // Aplica sem gravar (usado na carga e na sincronia vinda do UFVAI).
  function sync() { return paint(currentTheme()); }

  // Aplica e GRAVA — a escolha vale para o UFVAI e para esta janela.
  function persist(theme) {
    paint(theme);
    try {
      localStorage.setItem(THEME_COOKIE, theme);
      localStorage.setItem(THEME_CHOICE, theme);
      localStorage.setItem(LEGACY_KEY, theme === LIGHT ? 'light' : 'dark');
    } catch (e) {}
    try {
      document.cookie = THEME_COOKIE + '=' + encodeURIComponent(theme) +
        '; path=/; max-age=31536000; SameSite=Lax';
    } catch (e) {}
    // Avisa quem estiver na mesma janela (wrapper/iframe/pai), se houver.
    try {
      if (window.parent && window.parent !== window) {
        window.parent.postMessage({ type: 'ufvai-theme', theme: theme }, '*');
      }
    } catch (e) {}
    return theme;
  }

  window.ufvaiToggleTheme = function () {
    return persist(currentTheme() === LIGHT ? DARK : LIGHT);
  };

  // ── Header: padrão do wrapper do UFVAI ─────────────────────────────
  window.ufvaiHeader = function (section, opts) {
    const label = section || 'Voz';
    const o = opts || {};
    // O botão de ajustes só existe na conversa ao vivo (segundo parâmetro);
    // start.html, local.html e key.html seguem com o header original.
    const settingsBtn = o.settings
      ? `<button class="tb-icon" id="voice-settings-btn" type="button"
                aria-haspopup="dialog" aria-expanded="false"
                onclick="window.ufvaiToggleVoiceSettings&&window.ufvaiToggleVoiceSettings()"
                title="Ajustes da conversa" aria-label="Ajustes da conversa">${ICONS.settings}</button>`
      : '';
    return `<div id="topbar">
      <div class="logo">
        <span class="logo-waves">${ICONS.wavesLogo}</span>
        <span class="logo-p">UFV</span><span class="logo-ai">AI</span>
        <span class="logo-tag">voz</span>
      </div>
      <div class="status" id="ufvaiStatus" data-state="idle">
        <span class="status-dot"></span><span id="ufvaiStatusText">${label}</span>
      </div>
      <div class="tb-icons">
        ${settingsBtn}
        <button class="tb-icon" id="theme-toggle" type="button" data-theme="${currentTheme()}"
                onclick="ufvaiToggleTheme()" title="Alternar tema" aria-label="Alternar tema">${ICONS.themeSun}</button>
      </div>
      <div class="sep"></div>
      <a class="tb-btn btn-drive" href="${BASE}/start" title="Trocar motor">
        ${ICONS.swap}<span class="lb">Trocar motor</span>
      </a>
    </div>`;
  };

  // Status do cabeçalho (ponto + texto), usado pela conversa ao vivo.
  window.ufvaiSetStatus = function (text, state) {
    const t = document.getElementById('ufvaiStatusText');
    if (t && text) t.textContent = text;
    const box = document.getElementById('ufvaiStatus');
    if (box && state) box.dataset.state = state;
  };

  // ── carga + sincronia ao vivo com o UFVAI ──────────────────────────
  sync();

  // 1) outra aba do UFVAI gravou o tema (localStorage)
  window.addEventListener('storage', function (e) {
    if (!e.key || e.key === THEME_COOKIE || e.key === THEME_CHOICE || e.key === LEGACY_KEY) sync();
  });
  // 2) o wrapper/pai avisou por postMessage
  window.addEventListener('message', function (e) {
    const d = e && e.data;
    if (d && d.type === 'ufvai-theme' && isTheme(d.theme)) paint(d.theme);
  });
  // 3) a aba voltou ao foco / saiu do cache: relê o cookie
  document.addEventListener('visibilitychange', function () { if (!document.hidden) sync(); });
  window.addEventListener('pageshow', sync);
})();
