/* voice.js — Integração do Assistente de Voz LFM3-Omni ao UFVAI Web.
 * Adiciona ditado por voz (ASR) e leitura das respostas (TTS) usando o
 * servidor local do assistente (porta 8010), sem depender de APIs de nuvem.
 */
(function () {
  // Proxy same-origin: nunca falar com a porta 8010 direto (bloqueada no Colab).
  const VOICE_API = '/voz';
  let mediaRecorder = null;
  let audioChunks = [];
  let recording = false;
  let audioPlayer = new Audio();
  let voiceError = '';

  function getSessionId() {
    // A sessão ativa fica no estado interno do app (exposto para integrações)
    if (window.__ufvai && window.__ufvai.state) {
      return window.__ufvai.state.sessionId || null;
    }
    return null;
  }

  async function checkVoiceServer() {
    // v0.7.12-fix: usa o proxy same-origin /voz/* — é ele que dispara o
    // auto-start do servidor no .deb e devolve a causa real da falha.
    voiceError = '';
    try {
      const r = await fetch('/voz/api/status', { signal: AbortSignal.timeout(50000) });
      const d = await r.json();
      if (!r.ok && d.error) voiceError = d.error;
      if (d.log && !r.ok) voiceError += '\nLog: ' + d.log;
      return !!d.loaded;
    } catch (e) {
      voiceError = String(e);
      return false;
    }
  }

  function updateMicState(active, busy) {
    const btn = document.getElementById('voice-mic-btn');
    if (!btn) return;
    if (active) {
      btn.style.color = '#ef4444';
      btn.style.animation = 'pulse 1s infinite alternate';
      btn.textContent = '⏹️';
      btn.title = 'Parar gravação e transcrever';
    } else {
      btn.style.color = busy ? '#eab308' : '';
      btn.style.animation = '';
      btn.textContent = '🎤';
      btn.title = 'Falar com o UFVAI (LFM3-Omni)';
    }
  }

  async function toggleRecording() {
    const btn = document.getElementById('voice-mic-btn');
    if (recording) {
      if (mediaRecorder) mediaRecorder.stop();
      return;
    }

    const online = await checkVoiceServer();
    if (!online) {
      alert('O servidor de voz ainda não está disponível.\n\n'
        + (voiceError || 'Tente novamente em instantes.')
        + '\n\nUse Ctrl+M para escolher entre Google Live e LFM3-Omni.');
      return;
    }

    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      mediaRecorder = new MediaRecorder(stream);
      audioChunks = [];

      mediaRecorder.ondataavailable = e => audioChunks.push(e.data);
      mediaRecorder.onstop = async () => {
        recording = false;
        updateMicState(false, true);
        stream.getTracks().forEach(t => t.stop());

        const blob = new Blob(audioChunks, { type: 'audio/webm' });
        const fd = new FormData();
        fd.append('file', blob, 'audio.webm');

        const input = document.getElementById('input');
        const oldPlaceholder = input.placeholder;
        input.placeholder = 'Transcrevendo áudio localmente...';

        try {
          const res = await fetch(VOICE_API + '/api/transcribe', { method: 'POST', body: fd });
          const data = await res.json();
          if (data.text) {
            input.value = (input.value + ' ' + data.text).trim();
            input.dispatchEvent(new Event('input')); // ajusta altura do textarea
            // Envia automaticamente se o campo estava vazio antes do ditado
            if (window.__ufvaiVoiceAutoSend) {
              document.getElementById('send-btn')?.click();
            }
          } else if (data.error) {
            console.error('Erro ASR:', data.error);
          }
        } catch (e) {
          console.error('Falha na transcrição:', e);
        } finally {
          input.placeholder = oldPlaceholder;
          updateMicState(false, false);
        }
      };

      mediaRecorder.start();
      recording = true;
      updateMicState(true, false);
    } catch (e) {
      alert('Não foi possível acessar o microfone: ' + e.message);
    }
  }

  // Lê a última mensagem do assistente em voz alta
  async function speakLastMessage() {
    const msgs = document.querySelectorAll('.msg.assistant .msg-text, .message.assistant .text');
    if (!msgs.length) return;
    const text = msgs[msgs.length - 1].textContent;
    if (!text.trim()) return;

    try {
      const res = await fetch(VOICE_API + '/api/tts', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text: text.slice(0, 1000) })
      });
      if (res.ok) {
        const blob = await res.blob();
        audioPlayer.src = URL.createObjectURL(blob);
        audioPlayer.play();
      }
    } catch (e) {
      console.warn('TTS indisponível', e);
    }
  }

  // Inicialização
  document.addEventListener('DOMContentLoaded', () => {
    const btn = document.getElementById('voice-mic-btn');
    if (btn) btn.addEventListener('click', toggleRecording);

    // Ctrl+M e o botão da topbar ABREM SEMPRE o seletor de motor:
    // Google Live (baixa latência) ou LFM3-Omni (100% local).
    // Depois da escolha, o ditado começa automaticamente — sem erro de porta.
    const openVoicePicker = () => {
      window.open('/voz/start', '_blank', 'width=880,height=920');
    };

    const liveBtn = document.getElementById('voice-live-btn');
    if (liveBtn) liveBtn.addEventListener('click', openVoicePicker);

    document.addEventListener('keydown', e => {
      if ((e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey &&
          (e.key === 'm' || e.key === 'M')) {
        e.preventDefault();
        openVoicePicker();
      }
    });
  });
})();
