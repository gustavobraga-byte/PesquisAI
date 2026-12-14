"""Testes offline da v0.7.13 (sem bump) — LFM3-Omni na interface da conversa ao vivo.

Nenhum teste baixa o modelo, usa GPU, microfone, rede ou chave de API: o
``VoiceEngine`` é substituído por um duplo em memória e o WebSocket por um
objeto falso. O que é verificado é o CONTRATO que a página `live.html` já
consome hoje para o Gemini Live: mesmos eventos, mesmas chaves de `ready`,
mesmas ferramentas e as mesmas travas de aprovação.
"""
from __future__ import annotations

import asyncio
import base64
import io
import json
import struct
import sys
import time
import types
import wave
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
VOICE = ROOT / "voice"

# ── duplos ────────────────────────────────────────────────────────────────


def _wav_falso(segundos: float = 0.5, taxa: int = 24_000) -> bytes:
    """WAV PCM16 mono com um tom constante (o que o TTS local devolveria)."""
    total = int(segundos * taxa)
    amostras = struct.pack(f"<{total}h", *([1_000] * total))
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as arquivo:
        arquivo.setnchannels(1)
        arquivo.setsampwidth(2)
        arquivo.setframerate(taxa)
        arquivo.writeframes(amostras)
    return buffer.getvalue()


class FakeVoiceEngine:
    """Engine falso — nenhuma inferência real, sem torch nem modelo."""

    _instancia: "FakeVoiceEngine | None" = None

    def __init__(self):
        self.reset()

    @classmethod
    def get(cls) -> "FakeVoiceEngine":
        if cls._instancia is None:
            cls._instancia = cls()
        return cls._instancia

    def reset(self):
        self.loaded = True
        self.loading = False
        self.error = None
        self.device = "cpu"
        self.transcricoes: list[str] = []
        self.respostas: list[str] = []
        self.audios_transcritos: list[str] = []
        self.chamadas_chat: list[dict] = []
        self.chamadas_tts: list[dict] = []
        # A síntese real do LFM3 leva segundos; o duplo pode simular a lentidão
        # para o teste de barge-in ter uma janela de fala em curso.
        self.atraso_sintese = 0.0

    # mesma interface de voice/engine.py
    def transcribe(self, audio_path: str, language: str = "Portuguese") -> str:
        self.audios_transcritos.append(audio_path)
        if self.transcricoes:
            return self.transcricoes.pop(0)
        return "texto transcrito"

    def chat(self, text, history=None, system_prompt=None):
        self.chamadas_chat.append({
            "text": text,
            "history": list(history or []),
            "system_prompt": system_prompt or "",
        })
        if self.respostas:
            return self.respostas.pop(0)
        return json.dumps({"fala": "Entendi.", "ferramenta": None})

    def synthesize(self, text, language="Portuguese", gender="female"):
        self.chamadas_tts.append({"text": text, "language": language, "gender": gender})
        if self.atraso_sintese:
            time.sleep(self.atraso_sintese)
        return _wav_falso(0.4)


# O módulo `engine` real importa torch (pesado) e o modelo; os testes usam o
# duplo acima. Instalado antes de importar live_local/server.
_modulo_engine = types.ModuleType("engine")
_modulo_engine.VoiceEngine = FakeVoiceEngine  # type: ignore[attr-defined]
_modulo_engine.MODEL_DIR = VOICE / "model"  # type: ignore[attr-defined]
_modulo_engine.ADAPTER_DIR = VOICE / "adapter"  # type: ignore[attr-defined]
sys.modules.setdefault("engine", _modulo_engine)

for _caminho in (str(ROOT), str(VOICE)):
    if _caminho not in sys.path:
        sys.path.insert(0, _caminho)

import live  # noqa: E402
import live_local  # noqa: E402


class FakeBridge:
    """Ponte falsa com o motor UFVAI (nenhuma chamada de rede)."""

    def __init__(self):
        self.enviados: list[dict] = []

    def available(self) -> bool:
        return True

    def list_models(self, limit: int = 24) -> list[dict]:
        return [{"id": "m1", "name": "Modelo Gratuito", "free": True,
                 "providerID": "p1"}]

    def ensure_session(self, sid=None):
        return sid or "ses_falsa"

    def dispatch(self, prompt, sid=None, model=None):
        self.enviados.append({"prompt": prompt, "sid": sid, "model": model})
        return {"ok": True, "sid": sid or "ses_falsa", "msg_id": "msg_1"}

    def wait_result(self, sid, prompt_id="", timeout=120, poll=2.0, desde=None):
        return ""

    def andamento(self, sid=None):
        return {"ok": True, "resumo": "O motor está ocioso."}

    def enqueue(self, comando, sid=None):
        return {"ok": True, "queued": False}

    def verificar_sessao_voz(self):
        return {"ok": True, "encontrada": False, "ativa": False, "resumo": "nenhuma"}

    def criar_sessao_voz(self):
        return {"ok": True, "sid": "ses_nova", "titulo": "Assistente de voz (teste)"}

    def monitorar_sessao(self, sid):
        return {"ok": True, "sid": sid, "titulo": "Assistente de voz (teste)"}

    def resumir_sessao(self, sid=None, limite=30):
        return {"ok": True, "resumo": "nada registrado"}


class FakeWS:
    """WebSocket falso com a mesma forma de `receive()` do FastAPI."""

    def __init__(self):
        self.sent: list[dict] = []
        self.fechado = False
        self._fila: asyncio.Queue = asyncio.Queue()

    async def receive(self):
        return await self._fila.get()

    async def send_text(self, texto: str):
        self.sent.append(json.loads(texto))

    async def send_json(self, payload: dict):
        self.sent.append(dict(payload))

    async def close(self):
        self.fechado = True
        self._fila.put_nowait({"type": "websocket.disconnect"})

    def enviar_bytes(self, dados: bytes):
        self._fila.put_nowait({"type": "websocket.receive", "bytes": dados})

    def enviar_json(self, payload: dict):
        self._fila.put_nowait(
            {"type": "websocket.receive", "text": json.dumps(payload)}
        )


def _quadro(valor: int, amostras: int = 160) -> bytes:
    """10 ms de PCM16 a 16 kHz com amplitude constante."""
    return struct.pack(f"<{amostras}h", *([valor] * amostras))


def _fala_do_usuario(ws: FakeWS, quadros: int = 40, silencio: int = 80) -> None:
    """Envia ~400 ms de fala + ~800 ms de silêncio (corta o VAD)."""
    for _ in range(quadros):
        ws.enviar_bytes(_quadro(9_000))
    for _ in range(silencio):
        ws.enviar_bytes(_quadro(0))


async def _aguardar(ws: FakeWS, tipo: str, timeout: float = 15.0, **filtro):
    fim = time.monotonic() + timeout
    while time.monotonic() < fim:
        for evento in ws.sent:
            if evento.get("type") != tipo:
                continue
            if all(evento.get(chave) == valor for chave, valor in filtro.items()):
                return evento
        await asyncio.sleep(0.02)
    raise AssertionError(
        f"evento '{tipo}' {filtro} não chegou; recebidos: "
        f"{[e.get('type') for e in ws.sent]}"
    )


def _tipos(ws: FakeWS) -> list[str]:
    return [evento.get("type") for evento in ws.sent]


async def _sessao_local(ws: FakeWS, **opcoes):
    sessao = live_local.LocalLiveSession(ws, options=dict(opcoes, engine="lfm3"))
    sessao.bridge = FakeBridge()
    tarefa = asyncio.create_task(sessao.run())
    await _aguardar(ws, "ready")
    return sessao, tarefa


async def _encerrar(ws: FakeWS, tarefa) -> None:
    await ws.close()
    try:
        await asyncio.wait_for(tarefa, timeout=10)
    except (asyncio.TimeoutError, asyncio.CancelledError):  # pragma: no cover
        tarefa.cancel()


@pytest.fixture(autouse=True)
def _engine_limpo():
    engine = FakeVoiceEngine.get()
    engine.reset()
    yield engine
    engine.reset()


# ── contrato do motor local ───────────────────────────────────────────────


def test_normaliza_opcoes_do_motor_local():
    opcoes = live.normalize_live_options({"engine": "lfm3", "tone": "formal",
                                          "accent": "mineiro", "grill": "alto",
                                          "lang": "en_US", "gender": "masculina"})
    assert opcoes["engine"] == "lfm3"
    assert opcoes["model"] == live.LFM3_LOCAL_MODEL_ID == "lfm3-omni-2b"
    assert opcoes["model_label"] == "LFM3-Omni 2B (local)"
    assert opcoes["thinking"] == "auto"
    assert opcoes["gender"] == "masculina" == opcoes["voice"]
    assert (opcoes["tone"], opcoes["accent"], opcoes["grill"]) == (
        "formal", "mineiro", "alto")
    assert opcoes["language"] == "en_US" and opcoes["bcp47"] == "en-US"


def test_genero_invalido_cai_para_feminina():
    opcoes = live.normalize_live_options({"engine": "lfm3", "gender": "robô"})
    assert opcoes["gender"] == "feminina"


def test_pronto_tem_mesmas_chaves_do_gemini():
    """O `ready` do motor local não pode quebrar o painel de ajustes."""
    async def cenario():
        ws = FakeWS()
        sessao, tarefa = await _sessao_local(ws, tone="formal", gender="masculina")
        try:
            pronto = ws.sent[0]
            assert pronto["type"] == "ready"
            assert pronto["engine"] == "lfm3"
            assert pronto["model"] == "lfm3-omni-2b"
            assert set(pronto["settings"]) == {
                "model", "voice", "tone", "accent", "grill", "lang", "thinking"
            }
            assert pronto["settings"]["voice"] == "masculina"
            assert pronto["settings"]["tone"] == "formal"
            assert pronto["settings"]["thinking"] == "auto"
        finally:
            await _encerrar(ws, tarefa)

    asyncio.run(cenario())


def test_audio_vira_transcricao_resposta_audio_e_turno():
    """Fluxo completo: PCM16 → VAD → ASR → chat → TTS → chunks → turno."""
    engine = FakeVoiceEngine.get()
    engine.transcricoes = ["quero montar um comando"]
    engine.respostas = [json.dumps({"fala": "Qual é o tema do trabalho?",
                                    "ferramenta": None})]

    async def cenario():
        ws = FakeWS()
        sessao, tarefa = await _sessao_local(ws)
        try:
            _fala_do_usuario(ws)
            usuario = await _aguardar(ws, "transcript", role="user")
            assert usuario["text"] == "quero montar um comando"
            await _aguardar(ws, "turn_complete")

            assistentes = [e for e in ws.sent
                           if e.get("type") == "transcript" and e.get("role") == "assistant"]
            assert assistentes, "a assistente não transcreveu a resposta"
            assert "tema do trabalho" in " ".join(e["text"] for e in assistentes)

            audios = [e for e in ws.sent if e.get("type") == "audio"]
            assert audios, "nenhum chunk de áudio foi enviado"
            for evento in audios:
                assert evento["rate"] == 24_000
                pcm = base64.b64decode(evento["data"])
                assert pcm and len(pcm) % 2 == 0
            # WAV de 0,4 s a 24 kHz = 19.200 bytes de PCM16.
            assert sum(len(base64.b64decode(e["data"])) for e in audios) == 19_200

            # O WAV temporário do VAD existiu e foi apagado.
            assert engine.audios_transcritos
            assert not Path(engine.audios_transcritos[0]).exists()
            # TTS local: idioma e gênero do painel chegam ao engine.
            assert engine.chamadas_tts
            assert engine.chamadas_tts[0]["language"] == "Portuguese"
            assert engine.chamadas_tts[0]["gender"] == "female"
            # O system prompt local exige o JSON de ferramenta.
            assert '"ferramenta"' in engine.chamadas_chat[0]["system_prompt"]
        finally:
            await _encerrar(ws, tarefa)

    asyncio.run(cenario())


def test_texto_digitado_usa_o_mesmo_pipeline_sem_asr():
    engine = FakeVoiceEngine.get()
    engine.respostas = [json.dumps({"fala": "Claro, vamos começar.", "ferramenta": None})]

    async def cenario():
        ws = FakeWS()
        sessao, tarefa = await _sessao_local(ws)
        try:
            ws.enviar_json({"type": "text", "text": "Olá, tudo bem?"})
            await _aguardar(ws, "turn_complete")
            assert not engine.audios_transcritos, "texto não deve passar pelo ASR"
            assert engine.chamadas_chat[0]["text"] == "Olá, tudo bem?"
            assert any(e.get("type") == "audio" for e in ws.sent)
        finally:
            await _encerrar(ws, tarefa)

    asyncio.run(cenario())


def test_apresentar_comando_mostra_o_cartao():
    engine = FakeVoiceEngine.get()
    engine.respostas = [json.dumps({
        "fala": "Montei seu comando. Está aprovado?",
        "ferramenta": {"nome": "apresentar_comando",
                       "args": {"comando": "Faça uma revisão sobre o tema X."}},
    })]

    async def cenario():
        ws = FakeWS()
        sessao, tarefa = await _sessao_local(ws)
        try:
            ws.enviar_json({"type": "text", "text": "Monte o comando, por favor."})
            mostrar = await _aguardar(ws, "show_command")
            assert mostrar["command"] == "Faça uma revisão sobre o tema X."
            assert sessao.cmd_presented is True
            assert sessao.current_command == "Faça uma revisão sobre o tema X."
        finally:
            await _encerrar(ws, tarefa)

    asyncio.run(cenario())


def test_executar_comando_bloqueado_sem_aprovacao():
    engine = FakeVoiceEngine.get()
    engine.respostas = [json.dumps({
        "fala": "Vou executar agora.",
        "ferramenta": {"nome": "executar_comando",
                       "args": {"comando": "Faça uma revisão.", "modelo": {}}},
    })]

    async def cenario():
        ws = FakeWS()
        sessao, tarefa = await _sessao_local(ws)
        try:
            ws.enviar_json({"type": "text", "text": "Execute o comando."})
            bloqueado = await _aguardar(ws, "tool", name="executar_comando")
            assert bloqueado["status"] == "blocked"
            await _aguardar(ws, "turn_complete")
            assert "execute_command" not in _tipos(ws)
            assert sessao.bridge.enviados == []
        finally:
            await _encerrar(ws, tarefa)

    asyncio.run(cenario())


def test_executar_comando_liberado_apos_aprovacao():
    """Aprovação por voz/texto + comando apresentado libera a execução."""
    engine = FakeVoiceEngine.get()
    engine.respostas = [
        json.dumps({
            "fala": "Montei seu comando. Está aprovado?",
            "ferramenta": {"nome": "apresentar_comando",
                           "args": {"comando": "Faça uma revisão sobre o tema X."}},
        }),
        # 2º turno: o modelo não pede ferramenta → entra o fallback
        # determinístico (usuário aprovou + comando apresentado).
        json.dumps({"fala": "Executando agora.", "ferramenta": None}),
        json.dumps({"fala": "Pronto, seu comando já está em execução no UFVAI.",
                    "ferramenta": None}),
    ]

    async def cenario():
        ws = FakeWS()
        sessao, tarefa = await _sessao_local(ws)
        try:
            ws.enviar_json({"type": "text", "text": "Monte o comando."})
            await _aguardar(ws, "show_command")
            await _aguardar(ws, "turn_complete")
            assert sessao.user_approved is False

            ws.enviar_json({"type": "text", "text": "Sim, pode executar."})
            await _aguardar(ws, "user_approved")
            execucao = await _aguardar(ws, "execute_command")
            assert execucao["command"] == "Faça uma revisão sobre o tema X."
            assert sessao.bridge.enviados, "o comando não chegou ao motor"
            assert sessao.bridge.enviados[0]["prompt"] == "Faça uma revisão sobre o tema X."
            # Depois do envio, a aprovação é consumida (nova execução exige nova
            # confirmação) — a trava continua sendo a autoridade.
            assert sessao.user_approved is False
        finally:
            await _encerrar(ws, tarefa)

    asyncio.run(cenario())


def test_fallback_deterministico_lista_modelos():
    engine = FakeVoiceEngine.get()
    engine.respostas = [json.dumps({"fala": "Vou ver os modelos.", "ferramenta": None})]

    async def cenario():
        ws = FakeWS()
        sessao, tarefa = await _sessao_local(ws)
        try:
            ws.enviar_json({"type": "text", "text": "Quais modelos estão disponíveis?"})
            modelos = await _aguardar(ws, "models")
            assert modelos["models"][0]["name"] == "Modelo Gratuito"
        finally:
            await _encerrar(ws, tarefa)

    asyncio.run(cenario())


def test_marcadores_de_comando_viram_apresentar_comando():
    """Resposta em prosa com <<<COMANDO_UFVAI>>> também mostra o cartão."""
    engine = FakeVoiceEngine.get()
    engine.respostas = [
        "Pronto, montei o comando:\n"
        "<<<COMANDO_UFVAI>>>\nRevise o tema Y com dados oficiais.\n"
        "<<<FIM_COMANDO>>>\nEstá aprovado?"
    ]

    async def cenario():
        ws = FakeWS()
        sessao, tarefa = await _sessao_local(ws)
        try:
            ws.enviar_json({"type": "text", "text": "Monte o comando."})
            mostrar = await _aguardar(ws, "show_command")
            assert mostrar["command"] == "Revise o tema Y com dados oficiais."
            # As marcas não vão para o TTS.
            for chamada in engine.chamadas_tts:
                assert "COMANDO_UFVAI" not in chamada["text"]
        finally:
            await _encerrar(ws, tarefa)

    asyncio.run(cenario())


def test_barge_in_interrompe_a_fala():
    engine = FakeVoiceEngine.get()
    engine.atraso_sintese = 1.5  # janela em que a assistente está "falando"
    engine.respostas = [json.dumps({"fala": "Uma resposta bem longa para o teste.",
                                    "ferramenta": None})]

    async def cenario():
        ws = FakeWS()
        sessao, tarefa = await _sessao_local(ws)
        try:
            ws.enviar_json({"type": "text", "text": "Fale bastante."})
            await _aguardar(ws, "transcript", role="assistant")
            # Usuário começa a falar enquanto a assistente ainda sintetiza.
            for _ in range(10):
                ws.enviar_bytes(_quadro(9_000))
            await _aguardar(ws, "interrupted", timeout=10)
        finally:
            await _encerrar(ws, tarefa)

    asyncio.run(cenario())


def test_eco_da_transcricao_nao_duplica_turno():
    """A tela reenvia a transcrição da voz como texto; uma resposta só."""
    engine = FakeVoiceEngine.get()
    engine.transcricoes = ["sim, pode executar"]
    engine.respostas = [json.dumps({"fala": "Combinado.", "ferramenta": None})]

    async def cenario():
        ws = FakeWS()
        sessao, tarefa = await _sessao_local(ws)
        try:
            _fala_do_usuario(ws)
            await _aguardar(ws, "transcript", role="user")
            ws.enviar_json({"type": "text", "text": "sim, pode executar"})
            await _aguardar(ws, "turn_complete")
            await asyncio.sleep(0.3)
            assert len(engine.chamadas_chat) == 1
        finally:
            await _encerrar(ws, tarefa)

    asyncio.run(cenario())


# ── servidor: handshake sem chave do Gemini ───────────────────────────────


def test_handshake_lfm3_sem_chave_gemini(monkeypatch):
    from fastapi.testclient import TestClient

    import server

    monkeypatch.setattr(server, "_saved_gemini_key", lambda: "")
    for variavel in ("GEMINI_API_KEY", "GOOGLE_API_KEY",
                     "GOOGLE_GENERATIVE_AI_API_KEY"):
        monkeypatch.delenv(variavel, raising=False)

    with TestClient(server.app) as cliente:
        with cliente.websocket_connect("/ws/live") as ws:
            ws.send_json({"type": "settings", "engine": "lfm3", "tone": "formal",
                          "grill": "alto", "gender": "masculina"})
            pronto = ws.receive_json()

    assert pronto["type"] == "ready"
    assert pronto["engine"] == "lfm3"
    assert pronto["model"] == "lfm3-omni-2b"
    assert set(pronto["settings"]) == {
        "model", "voice", "tone", "accent", "grill", "lang", "thinking"
    }
    assert pronto["settings"]["tone"] == "formal"
    assert pronto["settings"]["grill"] == "alto"
    assert pronto["settings"]["voice"] == "masculina"
    assert pronto["settings"]["thinking"] == "auto"


def test_modelo_nao_carregado_envia_erro_com_status(monkeypatch):
    from fastapi.testclient import TestClient

    import server

    engine = FakeVoiceEngine.get()
    engine.loaded = False
    monkeypatch.setattr(server, "_model_weights_present", lambda: False)

    with TestClient(server.app) as cliente:
        with cliente.websocket_connect("/ws/live") as ws:
            ws.send_json({"type": "settings", "engine": "lfm3"})
            erro = ws.receive_json()

    assert erro["type"] == "error"
    assert erro["code"] == "model_not_loaded"
    assert "modelo" in erro["message"].lower()
    assert set(erro["status"]) == {
        "downloaded", "loaded", "loading", "downloading", "percent",
        "progress", "error",
    }
    assert erro["status"]["loaded"] is False


# ── o caminho do Gemini não mudou ─────────────────────────────────────────


def test_opcoes_do_gemini_continuam_iguais():
    opcoes = live.normalize_live_options({})
    assert opcoes["engine"] == "google"
    assert opcoes["model"] == live.DEFAULT_MODEL
    assert opcoes["voice"] == "Kore"
    assert opcoes["thinking"] == "auto"
    assert opcoes["tone"] == "natural"
    assert opcoes["accent"] == "neutro"
    assert opcoes["grill"] == "standard"
    assert opcoes["language"] in live.MOTOR_LANGUAGES
    assert opcoes["bcp47"] == live.MOTOR_LANGUAGES[opcoes["language"]][0]

    outras = live.normalize_live_options({
        "model": "gemini-4-live", "voice": "Zephyr", "tone": "formal",
        "accent": "gaúcho", "grill": "baixo", "lang": "es_ES",
        "thinking": "HIGH",
    })
    assert (outras["model"], outras["voice"], outras["tone"]) == (
        "gemini-4-live", "Zephyr", "formal")
    assert (outras["accent"], outras["grill"], outras["thinking"]) == (
        "gaúcho", "baixo", "HIGH")
    assert outras["bcp47"] == "es-ES"


def test_deteccao_de_aprovacao_extraida():
    assert live.LiveSession._detect_approval("sim, pode executar") is True
    assert live.LiveSession._detect_approval("está aprovado") is True
    assert live.LiveSession._detect_approval("assim mesmo") is False
    assert live.LiveSession._detect_approval("não, espera") is False
    assert live.LiveSession._detect_approval("quero mudar") is False


def test_sessao_gemini_exige_chave_e_cria_cliente(monkeypatch):
    """Sem chave, o caminho do Gemini segue pedindo a chave (inalterado)."""
    from fastapi.testclient import TestClient

    import server

    monkeypatch.setattr(server, "_saved_gemini_key", lambda: "")
    for variavel in ("GEMINI_API_KEY", "GOOGLE_API_KEY",
                     "GOOGLE_GENERATIVE_AI_API_KEY"):
        monkeypatch.delenv(variavel, raising=False)

    with TestClient(server.app) as cliente:
        with cliente.websocket_connect("/ws/live") as ws:
            ws.send_json({"type": "settings", "engine": "google",
                          "model": "gemini-3.8-live", "voice": "Kore"})
            erro = ws.receive_json()

    assert erro["type"] == "error"
    assert "GEMINI_API_KEY" in erro["message"]


def test_live_py_preserva_o_caminho_do_gemini():
    fonte = (VOICE / "live.py").read_text(encoding="utf-8")
    # A criação do cliente virou um método sobreponível (não foi removida).
    assert "self.client = self._make_client(api_key)" in fonte
    assert "genai.Client(" in fonte
    # A detecção de aprovação saiu do _upstream para um método reutilizável.
    assert "def _detect_approval" in fonte
    assert "await self._registrar_aprovacao(user_txt)" in fonte
    # O motor local reaproveita as travas herdadas, sem alterá-las.
    assert "if not self.cmd_presented or not self.user_approved:" in fonte
    assert "if not self.ajuste_pendente or not self.ajuste_aprovado or not ajuste:" in fonte


def test_pagina_unica_para_os_dois_motores():
    html = (VOICE / "static" / "live.html").read_text(encoding="utf-8")
    for marcador in ("engine", "lfm3", "model_not_loaded", "/api/local/status",
                     "/api/local/download", "/api/local/load"):
        assert marcador in html, marcador
    inicio = (VOICE / "static" / "start.html").read_text(encoding="utf-8")
    assert "/live?engine=google" in inicio
    assert "/live?engine=lfm3" in inicio
    assert "ufvai_voice_engine" in inicio
    # v0.7.13 (sem bump): a escolha explícita do seletor fica na sessão da
    # aba (sobrevive ao replaceState/recarregar) e a pré-checagem do modelo
    # acontece antes de abrir o WebSocket.
    assert "ufvai_voice_engine_session" in html
    assert "ufvai_voice_engine_session" in inicio
    assert "pronto=!!st.loaded" in html


def test_model_dir_persistente_no_drive():
    """Os pesos ficam fora de /tmp (senão somem a cada reinício do Colab)."""
    fonte = (VOICE / "engine.py").read_text(encoding="utf-8")
    assert "UFVAI_LFM3_MODEL_DIR" in fonte
    assert "modelos" in fonte and "lfm3-omni-2b" in fonte


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
