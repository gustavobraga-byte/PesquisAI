"""Motor local LFM3-Omni na MESMA interface da conversa ao vivo (v0.7.13, sem bump).

O modelo local entra como um "modelo" da conversa ao vivo: mesma página
(`static/live.html`), mesmos eventos WebSocket, mesmo menu de ajustes e as
mesmas nove ferramentas do Gemini Live. O que muda é só o transporte:

* **Sem function calling nativo** — o modelo responde em JSON
  (``{"fala": ..., "ferramenta": {...} | null}``) e o resultado da ferramenta
  volta para ele pelo adaptador. Há um *fallback* determinístico para os
  pedidos mais comuns, e as travas de segurança do ``_handle_tool_call``
  continuam sendo a autoridade (nada executa sem apresentado + aprovado).
* **Sem streaming** — ASR, chat e TTS são bloqueantes e rodam em executor.
  O áudio sai em pedaços de 200 ms depois de sintetizado.
* **VAD por energia** — o navegador continua enviando PCM16 16 kHz; o corte
  da fala é feito aqui (início por energia, fim por silêncio ≥ 700 ms).

Tudo o que é agnóstico de motor (ferramentas, travas, monitor do motor,
narrações, anexos) é HERDADO de :class:`live.LiveSession` sem modificação:
o adaptador :class:`LocalSessionAdapter` faz o papel do objeto ``session``
da API do Gemini.
"""
from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import math
import os
import re
import time
import uuid
import wave
from array import array
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

from bridge import UFVAIBridge
from engine import VoiceEngine
from live import (
    LFM3_LOCAL_MODEL_ID,
    LiveSession,
    build_system_instruction,
    normalize_live_options,
)

logger = logging.getLogger("lfm3-voz.local")

BASE = Path(__file__).resolve().parent
TMP = BASE / "tmp"
TMP.mkdir(exist_ok=True)

# ── Contrato de áudio (idêntico ao do Gemini Live) ───────────────────────
TAXA_ENTRADA = 16_000          # PCM16 mono do navegador
TAXA_SAIDA = 24_000            # PCM16 mono para o navegador
PEDACO_AUDIO_BYTES = 9_600     # 200 ms de PCM16 a 24 kHz

# ── Limites do turno local ───────────────────────────────────────────────
HISTORICO_MAX = 12             # últimas 12 mensagens enviadas ao modelo
FALA_MAX_CHARS = 1_200         # teto do texto sintetizado por turno
PEDACO_FALA_CHARS = 240        # tamanho-alvo de cada pedaço falado
MAX_CADEIA_FERRAMENTAS = 2     # resultados de ferramenta que voltam ao modelo
JANELA_ECO_SEGUNDOS = 6.0      # ignora o texto repetido pela tela

# Idioma do motor UFVAI → idioma pedido ao LFM3-Omni (prompt do engine).
IDIOMA_MOTOR = {
    "pt_BR": "Portuguese",
    "en_US": "English",
    "es_ES": "Spanish",
    "fr_FR": "French",
}
# Gênero escolhido no painel → gênero pedido ao LFM3-Omni (prompt do engine).
GENERO_MOTOR = {"feminina": "female", "masculina": "male"}

# As nove ferramentas de live.py — o nome precisa bater exatamente.
NOMES_FERRAMENTAS = frozenset({
    "apresentar_comando", "solicitar_arquivo", "listar_modelos",
    "executar_comando", "consultar_andamento", "enfileirar_ajuste",
    "consultar_ufvai", "verificar_sessao_voz", "escolher_sessao_voz",
})
# Ferramentas cujo resultado NÃO volta ao modelo: a fala do mesmo turno já
# foi pedida junto com a chamada (evita a assistente responder duas vezes).
FERRAMENTAS_SEM_RETORNO = frozenset({"apresentar_comando", "solicitar_arquivo"})

MARCADORES_COMANDO = re.compile(
    r"<<<COMANDO_UFVAI>>>([\s\S]*?)<<<FIM_COMANDO>>>", re.IGNORECASE
)

ADENDO_LOCAL = (
    "\n\n=== MODO LOCAL (LFM3-Omni, sem function calling nativo) ===\n"
    "Você NÃO tem ferramentas nativas nesta sessão. Responda SEMPRE com UM "
    "único objeto JSON, sem texto antes ou depois e sem cercas markdown:\n"
    '{"fala": "<texto que será falado em voz>", "ferramenta": '
    '{"nome": "<uma das 9>", "args": {...}} | null}\n'
    "Regras do JSON:\n"
    "- 'fala' é obrigatório: é exatamente o que será sintetizado em voz "
    "(frases curtas, sem markdown, sem as marcas <<<COMANDO_UFVAI>>>).\n"
    "- 'ferramenta' é null quando nenhuma ferramenta for necessária.\n"
    "- Nunca invente dados, estatísticas nem referências.\n"
    "Ferramentas permitidas (nome → args):\n"
    '  apresentar_comando → {"comando": "<texto completo do comando>"}\n'
    '  executar_comando → {"comando": "<texto>", "modelo": {"id": "...", '
    '"providerID": "...", "name": "..."}}\n'
    '  solicitar_arquivo → {"motivo": "<frase curta em português>"}\n'
    '  listar_modelos → {}\n'
    '  consultar_andamento → {}\n'
    '  enfileirar_ajuste → {"comando": "<texto revisado>"}\n'
    '  consultar_ufvai → {"pergunta": "<pedido completo>"}\n'
    '  verificar_sessao_voz → {}\n'
    '  escolher_sessao_voz → {"acao": "monitorar" | "nova"}\n'
    "As travas continuam valendo: só chame executar_comando DEPOIS de "
    "apresentar o comando e de ouvir a aprovação; só chame enfileirar_ajuste "
    "DEPOIS de apresentar o ajuste e de ouvir a aprovação.\n"
)


# ── Estado do modelo local (mesmo contrato de /api/local/status) ─────────
def _pesos_locais() -> bool:
    """Há pesos do modelo em disco? (checagem simples, sem rede)."""
    try:
        from engine import MODEL_DIR

        arquivo = MODEL_DIR / "model.safetensors"
        return arquivo.exists() and arquivo.stat().st_size > 1_000_000_000
    except Exception:  # noqa: BLE001 — nunca derruba a sessão
        return False


def status_local(engine) -> dict:
    """Mesmo payload de ``GET /api/local/status``, para o painel da página."""
    dl: dict = {}
    baixado = False
    try:
        # Import tardio: server.py importa este módulo; fazer isso no topo
        # criaria um ciclo. Aqui os dois já estão carregados.
        import server as _servidor

        dl = dict(getattr(_servidor, "_DL_STATE", {}) or {})
        baixado = bool(_servidor._model_weights_present())
    except Exception as exc:  # noqa: BLE001 — servidor isolado ou em teste
        logger.debug("Status do download indisponível (%s); usando checagem local.", exc)
        baixado = _pesos_locais()
    return {
        "downloaded": baixado,
        "loaded": bool(getattr(engine, "loaded", False)),
        "loading": bool(getattr(engine, "loading", False)),
        "downloading": bool(dl.get("running", False)),
        "percent": int(dl.get("percent", 0) or 0),
        "progress": str(dl.get("message", "") or ""),
        "error": getattr(engine, "error", None) or dl.get("error") or None,
    }


# ── VAD por energia ──────────────────────────────────────────────────────
@dataclass
class ResultadoVAD:
    """O que um quadro de áudio produziu no VAD."""

    fala_iniciada: bool = False
    fala_terminada: bool = False
    audio: bytes = b""


class EnergyVAD:
    """Segmenta a fala do usuário por energia (RMS) do PCM16.

    * início: ``inicio_quadros`` quadros consecutivos acima do limiar;
    * fim: ``silencio_ms`` de silêncio (padrão 700 ms);
    * descarte: fala com menos de ``fala_min_ms`` (padrão 300 ms);
    * pré-roll: ``preroll_ms`` de áudio anterior ao início, para não comer
      a primeira sílaba;
    * teto: ``max_ms`` evita acumular áudio para sempre se o usuário deixar
      o microfone ligado com ruído.

    Nada aqui depende de relógio: a duração vem do tamanho dos quadros, o
    que deixa o comportamento determinístico (e testável sem microfone).
    """

    def __init__(self, taxa: int = TAXA_ENTRADA, limiar: float | None = None,
                 silencio_ms: float = 700.0, fala_min_ms: float = 300.0,
                 preroll_ms: float = 250.0, inicio_quadros: int = 3,
                 max_ms: float = 30_000.0):
        self.taxa = int(taxa)
        if limiar is None:
            limiar = float(os.environ.get("UFVAI_VOZ_VAD_LIMIAR", "0.02"))
        self.limiar = float(limiar)
        self.silencio_ms = float(silencio_ms)
        self.fala_min_ms = float(fala_min_ms)
        self.preroll_ms = float(preroll_ms)
        self.inicio_quadros = max(1, int(inicio_quadros))
        self.max_ms = float(max_ms)
        self._pre_max_bytes = max(0, int(self.preroll_ms / 1000 * self.taxa * 2))
        self.reset()

    def reset(self) -> None:
        self._buffer = bytearray()
        self._pre: deque[bytes] = deque()
        self._pre_bytes = 0
        self._fala_ms = 0.0
        self._silencio_ms = 0.0
        self._consecutivos = 0
        self.ativo = False

    def _rms(self, pcm: bytes) -> float:
        if len(pcm) < 2:
            return 0.0
        amostras = array("h")
        amostras.frombytes(pcm[: len(pcm) - (len(pcm) % 2)])
        if not amostras:
            return 0.0
        soma = 0
        for valor in amostras:
            soma += valor * valor
        return math.sqrt(soma / len(amostras)) / 32768.0

    def _duracao_ms(self, pcm: bytes) -> float:
        return (len(pcm) / 2 / self.taxa) * 1000.0

    def push(self, pcm: bytes) -> ResultadoVAD:
        """Alimenta um quadro; devolve o que ele produziu."""
        resultado = ResultadoVAD()
        if not pcm:
            return resultado
        duracao = self._duracao_ms(pcm)
        fala = self._rms(pcm) >= self.limiar

        if not self.ativo:
            # Pré-roll: guarda os últimos `preroll_ms` para colar no início.
            self._pre.append(pcm)
            self._pre_bytes += len(pcm)
            while self._pre and self._pre_bytes - len(self._pre[0]) >= self._pre_max_bytes:
                self._pre_bytes -= len(self._pre.popleft())
            self._consecutivos = self._consecutivos + 1 if fala else 0
            if self._consecutivos >= self.inicio_quadros:
                self.ativo = True
                resultado.fala_iniciada = True
                self._buffer = bytearray()
                for quadro in self._pre:
                    self._buffer += quadro
                self._fala_ms = duracao * self._consecutivos
                self._silencio_ms = 0.0
                self._pre.clear()
                self._pre_bytes = 0
            return resultado

        self._buffer += pcm
        if fala:
            self._fala_ms += duracao
            self._silencio_ms = 0.0
        else:
            self._silencio_ms += duracao

        estourou = self._duracao_ms(bytes(self._buffer)) >= self.max_ms
        if self._silencio_ms >= self.silencio_ms or estourou:
            resultado.fala_terminada = True
            audio = bytes(self._buffer)
            fala_ms = self._fala_ms
            self.reset()
            if fala_ms >= self.fala_min_ms:
                resultado.audio = audio
            else:
                logger.info("VAD descartou uma fala curta demais (%.0f ms).", fala_ms)
        return resultado

    def flush(self) -> ResultadoVAD:
        """Devolve a fala em curso (usado ao encerrar a sessão)."""
        resultado = ResultadoVAD()
        if not self.ativo:
            self.reset()
            return resultado
        audio = bytes(self._buffer)
        fala_ms = self._fala_ms
        self.reset()
        resultado.fala_terminada = True
        if fala_ms >= self.fala_min_ms:
            resultado.audio = audio
        return resultado


# ── WAV do engine → PCM16 ────────────────────────────────────────────────
def _reamostrar(pcm: bytes, origem: int, destino: int) -> bytes:
    """Reamostragem linear simples (só entra em ação se a taxa vier errada)."""
    if origem == destino or not pcm or origem <= 0 or destino <= 0:
        return pcm
    try:
        import numpy as np

        amostras = np.frombuffer(pcm, dtype="<i2").astype("float32")
        n_destino = max(1, int(len(amostras) * destino / origem))
        posicoes = np.linspace(0, len(amostras) - 1, num=n_destino)
        interpolado = np.interp(posicoes, np.arange(len(amostras)), amostras)
        return np.clip(interpolado, -32768, 32767).astype("<i2").tobytes()
    except Exception as exc:  # noqa: BLE001 — sem numpy, mantém a taxa original
        logger.warning("Não foi possível reamostrar %d→%d Hz: %s", origem, destino, exc)
        return pcm


def wav_para_pcm16(dados: bytes) -> tuple[bytes, int]:
    """Converte o WAV devolvido pelo engine em PCM16 mono little-endian.

    Devolve ``(pcm, taxa)``; em falha devolve ``(b"", 0)`` — a sessão segue
    sem áudio (o texto continua aparecendo na tela).
    """
    if not dados:
        return b"", 0
    try:
        import numpy as np
        import soundfile as sf

        with sf.SoundFile(io.BytesIO(dados)) as arquivo:
            taxa = int(arquivo.samplerate)
            amostras = arquivo.read(dtype="float32", always_2d=True)
        mono = amostras.mean(axis=1) if amostras.shape[1] > 1 else amostras[:, 0]
        limitado = np.clip(mono, -1.0, 1.0)
        return (limitado * 32767.0).astype("<i2").tobytes(), taxa
    except Exception as exc:  # noqa: BLE001 — cai para o módulo wave
        logger.debug("soundfile indisponível para o WAV do engine: %s", exc)

    try:
        with wave.open(io.BytesIO(dados), "rb") as arquivo:
            taxa = int(arquivo.getframerate())
            canais = int(arquivo.getnchannels())
            largura = int(arquivo.getsampwidth())
            bruto = arquivo.readframes(arquivo.getnframes())
        if largura != 2:
            raise ValueError(f"largura de amostra {largura} bytes (esperado 2)")
        amostras = array("h")
        amostras.frombytes(bruto[: len(bruto) - (len(bruto) % 2)])
        if canais > 1:
            mono = array("h", bytes(2 * (len(amostras) // canais)))
            for i in range(len(mono)):
                base = i * canais
                mono[i] = int(sum(amostras[base:base + canais]) / canais)
            amostras = mono
        return amostras.tobytes(), taxa
    except Exception as exc:  # noqa: BLE001
        logger.warning("Não foi possível decodificar o WAV do engine: %s", exc)
        return b"", 0


def gravar_wav(caminho: Path, pcm: bytes, taxa: int = TAXA_ENTRADA) -> None:
    """Grava PCM16 mono em WAV (formato aceito por ``engine.transcribe``)."""
    with wave.open(str(caminho), "wb") as arquivo:
        arquivo.setnchannels(1)
        arquivo.setsampwidth(2)
        arquivo.setframerate(int(taxa))
        arquivo.writeframes(pcm)


# ── Resposta do modelo: JSON tolerante + fallback determinístico ─────────
def _extrair_json(texto: str) -> dict | None:
    """Procura um objeto JSON válido em texto com cercas ou prosa extra."""
    bruto = str(texto or "").strip()
    if not bruto:
        return None
    sem_cerca = re.sub(r"^```(?:json)?\s*|\s*```$", "", bruto, flags=re.I | re.M).strip()
    for candidato in (sem_cerca, bruto):
        try:
            objeto = json.loads(candidato)
            if isinstance(objeto, dict):
                return objeto
        except Exception:  # noqa: BLE001 — segue para a varredura
            pass
    inicio = bruto.find("{")
    while inicio != -1:
        profundidade = 0
        em_string = False
        escape = False
        for i in range(inicio, len(bruto)):
            caractere = bruto[i]
            if em_string:
                if escape:
                    escape = False
                elif caractere == "\\":
                    escape = True
                elif caractere == '"':
                    em_string = False
                continue
            if caractere == '"':
                em_string = True
            elif caractere == "{":
                profundidade += 1
            elif caractere == "}":
                profundidade -= 1
                if profundidade == 0:
                    try:
                        objeto = json.loads(bruto[inicio:i + 1])
                        if isinstance(objeto, dict):
                            return objeto
                    except Exception:  # noqa: BLE001 — tenta o próximo "{"
                        pass
                    break
        inicio = bruto.find("{", inicio + 1)
    return None


def _limpar_para_fala(texto: str) -> str:
    """Tira marcas de markdown e blocos de comando do texto que será falado."""
    limpo = MARCADORES_COMANDO.sub(" ", str(texto or ""))
    limpo = re.sub(r"```[\s\S]*?```", " ", limpo)
    limpo = re.sub(r"[`*_#>]", " ", limpo)
    limpo = re.sub(r"\s+", " ", limpo).strip()
    return limpo[:FALA_MAX_CHARS]


def parse_resposta(texto: str) -> tuple[str, dict | None, str]:
    """Separa a resposta do modelo em ``(fala, ferramenta, comando)``.

    Tolerante a cercas markdown, texto extra e JSON parcial. Quando a
    resposta traz ``<<<COMANDO_UFVAI>>>…<<<FIM_COMANDO>>>`` e nenhuma
    ferramenta explícita, trata como ``apresentar_comando``.
    """
    bruto = str(texto or "")
    comando = ""
    achado = MARCADORES_COMANDO.search(bruto)
    if achado:
        comando = achado.group(1).strip()

    objeto = _extrair_json(bruto)
    fala = ""
    ferramenta: dict | None = None
    if objeto is not None:
        for chave in ("fala", "texto", "resposta", "resposta_voz"):
            valor = objeto.get(chave)
            if isinstance(valor, str) and valor.strip():
                fala = valor.strip()
                break
        bruta = objeto.get("ferramenta") or objeto.get("tool")
        if isinstance(bruta, dict):
            nome = str(bruta.get("nome") or bruta.get("name") or "").strip()
            args = bruta.get("args")
            if not isinstance(args, dict):
                args = bruta.get("argumentos") or bruta.get("arguments") or {}
            if nome in NOMES_FERRAMENTAS and isinstance(args, dict):
                ferramenta = {"nome": nome, "args": dict(args)}

    if not fala:
        # Sem JSON válido: o texto inteiro é a fala (tirando o bloco JSON
        # residual e as marcas de comando, que iriam para o TTS).
        fala = bruto
        if objeto is None and ("\"fala\"" in bruto or "\"ferramenta\"" in bruto):
            inicio = bruto.find("{")
            fim = bruto.rfind("}")
            if inicio != -1 and fim > inicio:
                fala = bruto[:inicio] + bruto[fim + 1:]
            elif inicio != -1:
                # JSON truncado (sem o fecha-chaves): descarta o resto.
                fala = bruto[:inicio]
    fala = _limpar_para_fala(fala)

    if ferramenta is None and comando:
        ferramenta = {"nome": "apresentar_comando", "args": {"comando": comando}}
    return fala, ferramenta, comando


def dividir_para_fala(texto: str, limite: int = PEDACO_FALA_CHARS) -> list[str]:
    """Quebra o texto em pedaços falados (frases inteiras até ``limite``)."""
    limpo = str(texto or "").strip()
    if not limpo:
        return []
    frases = [p.strip() for p in re.split(r"(?<=[.!?…])\s+|\n+", limpo) if p.strip()]
    pedacos: list[str] = []
    atual = ""
    for frase in frases:
        if not atual:
            atual = frase
        elif len(atual) + 1 + len(frase) <= limite:
            atual = atual + " " + frase
        else:
            pedacos.append(atual)
            atual = frase
        while len(atual) > limite * 2:  # frase gigante: corta com segurança
            pedacos.append(atual[:limite])
            atual = atual[limite:].lstrip()
    if atual:
        pedacos.append(atual)
    return pedacos


# ── Adaptador: faz o papel do objeto `session` da API do Gemini ──────────
class LocalSessionAdapter:
    """Objeto entregue aos métodos herdados de :class:`LiveSession`.

    Cada envio vira um turno local enfileirado (nunca bloqueia quem chamou):
    texto do usuário, narração do sistema ou resultado de ferramenta.
    """

    def __init__(self, sessao: "LocalLiveSession"):
        self.sessao = sessao

    async def send_client_content(self, turns=None, turn_complete: bool = True):
        await self.sessao._enfileirar_turno(_texto_do_turno(turns), origem="texto")

    async def send_tool_response(self, function_responses=None):
        for resposta in function_responses or []:
            nome = str(getattr(resposta, "name", "") or "")
            ident = str(getattr(resposta, "id", "") or "")
            conteudo = getattr(resposta, "response", None) or {}
            if nome in FERRAMENTAS_SEM_RETORNO:
                logger.info(
                    "Resultado de %s não volta ao modelo (fala já pedida no turno).",
                    nome,
                )
                continue
            await self.sessao._enfileirar_resultado_ferramenta(nome, ident, conteudo)

    async def send_realtime_input(self, audio=None, video=None, **_kwargs):
        if audio is not None:
            await self.sessao._receber_audio(bytes(getattr(audio, "data", b"") or b""))
        if video is not None:
            # O motor local não tem quadro visual: o OCR do anexo já segue
            # no texto do turno (LiveSession._receive_attachment).
            logger.info(
                "Quadro visual de %d bytes ignorado (motor local sem visão).",
                len(getattr(video, "data", b"") or b""),
            )


def _texto_do_turno(turns) -> str:
    """Lê ``role``/``parts[i].text`` de um ``types.Content`` (ou lista deles)."""
    if turns is None:
        return ""
    blocos = list(turns) if isinstance(turns, (list, tuple)) else [turns]
    textos: list[str] = []
    for bloco in blocos:
        partes = getattr(bloco, "parts", None) or []
        for parte in partes:
            texto = getattr(parte, "text", None)
            if texto:
                textos.append(str(texto))
    return "\n".join(textos).strip()


# ── A sessão local ───────────────────────────────────────────────────────
class LocalLiveSession(LiveSession):
    """Conversa ao vivo com o LFM3-Omni usando a interface do Gemini Live."""

    # Sem chave nem modelo de visão: o PDF degrada para os extratores locais.
    permite_gemini_pdf = False

    def _make_client(self, api_key: str):
        """O motor local não usa o SDK do Gemini (sobrepõe o da sessão base)."""
        return None

    def __init__(self, websocket, api_key: str = "", model: str | None = None,
                 options: dict | None = None):
        super().__init__(
            websocket, api_key=api_key or "", model=model,
            options=_opcoes_lfm3(options),
        )
        self.engine = "lfm3"
        self.engine_local = VoiceEngine.get()
        self._adapter = LocalSessionAdapter(self)
        self._vad = EnergyVAD()
        self._fila_turnos: asyncio.Queue = asyncio.Queue()
        self._worker_task = None
        self._historico: list[dict] = []
        self._falando = False
        self._interromper = False
        self._profundidade_atual = 0
        self._ultimo_texto: tuple[str, float] | None = None
        self._system_prompt = (
            build_system_instruction(self.options) + ADENDO_LOCAL
        )
        logger.info(
            "Sessão local pronta: modelo=%s gênero=%s idioma=%s",
            self.options["model"], self.options.get("gender"),
            self.options.get("language"),
        )

    # ── ciclo de vida ────────────────────────────────────────────────────
    async def run(self):
        """Mesmo contrato de :meth:`LiveSession.run`, sem o SDK do Gemini."""
        engine = self.engine_local
        if not getattr(engine, "loaded", False):
            await self._send_json({
                "type": "error",
                "code": "model_not_loaded",
                "message": (
                    "O modelo local LFM3-Omni ainda não está carregado. "
                    "Baixe/carregue o modelo nesta página para iniciar a conversa."
                ),
                "status": status_local(engine),
            })
            await self.close()
            return

        opts = self.options
        try:
            await self._send_json({
                "type": "ready",
                "model": self.model,
                "engine": "lfm3",
                # Mesmas chaves do `ready` do Gemini — o painel de ajustes e a
                # transcrição da página não mudam entre os motores.
                "settings": {
                    "model": opts["model"],
                    "voice": opts["voice"],
                    "tone": opts["tone"],
                    "accent": opts["accent"],
                    "grill": opts["grill"],
                    "lang": opts["bcp47"],
                    "thinking": opts["thinking"],
                },
            })
            # Mesma verificação inicial do Gemini (sessão de voz corrente).
            self._checagem_sessao_task = asyncio.create_task(
                self._verificar_sessao_inicial(self._adapter)
            )
            # Turnos em segundo plano; o upstream encerra quando o navegador
            # desconecta e `close()` cancela o worker.
            self._worker_task = asyncio.create_task(self._worker())
            await self._upstream(self._adapter)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Sessão local encerrada com erro")
            await self._send_json({"type": "error", "message": str(exc)})
        finally:
            await self.close()

    async def close(self):
        """Cancela as tarefas locais e delega o resto ao ``close`` herdado."""
        for tarefa in (self._worker_task, self._checagem_sessao_task):
            if tarefa and not tarefa.done():
                tarefa.cancel()
        await super().close()

    # ── entrada do navegador ─────────────────────────────────────────────
    async def _upstream(self, session):
        """Áudio/texto do navegador → fila de turnos locais."""
        audio_frames = 0
        try:
            while not self._closed:
                frame = await self.ws.receive()
                if frame.get("type") == "websocket.disconnect":
                    logger.info("Cliente desconectou (upstream local).")
                    break
                raw = frame.get("bytes")
                if raw is None:
                    raw = frame.get("text")
                if raw is None:
                    continue
                if isinstance(raw, bytes):
                    audio_frames += 1
                    if audio_frames % 100 == 1:
                        logger.info("Áudio do microfone fluindo (%d frames).", audio_frames)
                    await session.send_realtime_input(
                        audio=SimpleNamespace(
                            data=raw, mime_type="audio/pcm;rate=16000"
                        )
                    )
                    continue
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                kind = msg.get("type")
                if kind == "text":
                    texto = msg.get("text", "")
                    logger.info("Texto do usuário: %s", str(texto)[:80])
                    # Mesma detecção de aprovação do Gemini (método herdado).
                    await self._registrar_aprovacao(texto)
                    await self._enfileirar_turno(texto, origem="texto")
                elif kind == "audio":
                    try:
                        chunk = base64.b64decode(msg.get("data", ""))
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("Base64 inválido no áudio: %s", exc)
                        continue
                    await session.send_realtime_input(
                        audio=SimpleNamespace(
                            data=chunk, mime_type="audio/pcm;rate=16000"
                        )
                    )
                elif kind in ("attachment", "file"):
                    # Herdado: extrai o texto do anexo e envia como turno.
                    await self._receive_attachment(session, msg)
                elif kind == "close":
                    break
        except asyncio.CancelledError:
            return
        except Exception as exc:  # noqa: BLE001
            logger.info("Upstream local encerrado: %s", exc)

    # ── áudio do navegador: VAD → ASR ────────────────────────────────────
    async def _receber_audio(self, pcm: bytes) -> None:
        """Alimenta o VAD; fala detectada vira turno (e interrompe o TTS)."""
        if not pcm:
            return
        resultado = self._vad.push(pcm)
        if resultado.fala_iniciada and self._falando:
            # Barge-in: o usuário começou a falar por cima da assistente.
            self._interromper = True
            logger.info("Barge-in detectado — interrompendo a fala da assistente.")
            await self._send_json({"type": "interrupted"})
        if resultado.fala_terminada and resultado.audio:
            await self._transcrever_e_enfileirar(resultado.audio)

    async def _transcrever_e_enfileirar(self, pcm: bytes) -> None:
        """WAV temporário → ``engine.transcribe`` (executor) → turno."""
        caminho = TMP / f"vad_{uuid.uuid4().hex}.wav"
        try:
            gravar_wav(caminho, pcm, TAXA_ENTRADA)
            loop = asyncio.get_running_loop()
            texto = await loop.run_in_executor(None, self._transcrever, str(caminho))
        except Exception as exc:  # noqa: BLE001
            logger.exception("Falha no ASR local")
            await self._send_json({
                "type": "tool", "name": "lfm3", "status": "blocked",
                "message": f"⚠️ Não foi possível transcrever o áudio: {exc}",
            })
            return
        finally:
            caminho.unlink(missing_ok=True)

        texto = str(texto or "").strip()
        if not texto:
            logger.info("ASR local devolveu texto vazio; turno ignorado.")
            return
        await self._send_json({"type": "transcript", "role": "user", "text": texto})
        # Aprovação por voz: a mesma regra usada no texto digitado.
        await self._registrar_aprovacao(texto)
        await self._enfileirar_turno(texto, origem="voz")

    def _transcrever(self, caminho: str) -> str:
        return self.engine_local.transcribe(
            caminho, language=IDIOMA_MOTOR.get(self.options.get("language"), "Portuguese")
        )

    # ── fila de turnos ───────────────────────────────────────────────────
    async def _enfileirar_turno(self, texto: str, origem: str = "texto",
                                profundidade: int = 0) -> None:
        """Enfileira um turno sem bloquear quem chamou."""
        texto = str(texto or "").strip()
        if not texto or self._closed:
            return
        if origem in ("texto", "voz"):
            if self._falando:
                # Texto digitado durante a fala também interrompe (como no
                # Gemini, em que o novo turno corta a resposta anterior).
                self._interromper = True
                await self._send_json({"type": "interrupted"})
            if self._turno_repetido(texto):
                logger.info(
                    "Turno repetido ignorado (eco da transcrição na tela): %s",
                    texto[:60],
                )
                return
            self._ultimo_texto = (texto, time.monotonic())
        self._fila_turnos.put_nowait((texto, origem, profundidade))

    def _turno_repetido(self, texto: str) -> bool:
        """A tela reenvia a transcrição da voz como texto; não responder 2×."""
        if not self._ultimo_texto:
            return False
        anterior, quando = self._ultimo_texto
        if (time.monotonic() - quando) > JANELA_ECO_SEGUNDOS:
            return False
        return anterior.strip().lower() == texto.strip().lower()

    async def _enfileirar_resultado_ferramenta(self, nome: str, ident: str,
                                               resposta) -> None:
        """Devolve o resultado da ferramenta ao modelo (novo turno)."""
        if self._profundidade_atual >= MAX_CADEIA_FERRAMENTAS:
            logger.warning(
                "Cadeia de ferramentas interrompida em %s (limite %d).",
                nome, MAX_CADEIA_FERRAMENTAS,
            )
            return
        try:
            bruto = json.dumps(resposta, ensure_ascii=False, default=str)
        except Exception:  # noqa: BLE001
            bruto = str(resposta)
        texto = (
            f"[RESULTADO DA FERRAMENTA {nome} — não é fala do usuário]\n"
            f"{bruto}\n"
            "Responda ao usuário em VOZ, em UMA frase curta, usando APENAS "
            "estes dados. Não invente nada."
        )
        self._fila_turnos.put_nowait(
            (texto, "ferramenta", self._profundidade_atual + 1)
        )

    async def _worker(self) -> None:
        """Processa os turnos em série (o modelo local é um só)."""
        while not self._closed:
            try:
                texto, origem, profundidade = await self._fila_turnos.get()
            except asyncio.CancelledError:
                return
            try:
                await self._processar_turno(texto, origem, profundidade)
            except asyncio.CancelledError:
                return
            except Exception as exc:  # noqa: BLE001
                logger.exception("Turno local falhou")
                await self._send_json({
                    "type": "tool", "name": "lfm3", "status": "blocked",
                    "message": f"⚠️ Falha no turno local: {exc}",
                })

    async def _processar_turno(self, texto: str, origem: str,
                               profundidade: int = 0) -> None:
        """Um turno: chat → parse → ferramenta → fala → ``turn_complete``."""
        self._interromper = False
        self._profundidade_atual = profundidade
        loop = asyncio.get_running_loop()
        resposta = await loop.run_in_executor(None, self._chat, texto)
        fala, ferramenta, _comando = parse_resposta(resposta)
        if ferramenta is None and origem in ("texto", "voz"):
            ferramenta = self._ferramenta_por_regra(texto)

        if origem in ("texto", "voz"):
            self._historico.append({"role": "user", "content": texto})
        if fala:
            self._historico.append({"role": "assistant", "content": fala})
        del self._historico[:-HISTORICO_MAX]

        if ferramenta is not None:
            await self._chamar_ferramenta(ferramenta)
        if fala:
            await self._falar(fala)
        await self._send_json({"type": "turn_complete"})

    def _chat(self, texto: str) -> str:
        return self.engine_local.chat(
            texto, history=self._historico[-HISTORICO_MAX:],
            system_prompt=self._system_prompt,
        )

    def _ferramenta_por_regra(self, texto_usuario: str) -> dict | None:
        """Fallback determinístico quando o modelo não pede a ferramenta.

        As travas do ``_handle_tool_call`` continuam valendo: aqui só se
        sugere a ferramenta, nunca se executa nada direto.
        """
        baixo = str(texto_usuario or "").lower().strip()
        if not baixo:
            return None
        # 1) Aprovação explícita + comando apresentado → executar_comando.
        if (
            self.cmd_presented and self.current_command and self.user_approved
            and self._detect_approval(texto_usuario)
        ):
            return {
                "nome": "executar_comando",
                "args": {"comando": self.current_command},
            }
        # 2) "quais modelos / modelos disponíveis" → listar_modelos.
        if re.search(
            r"\bmodelos?\b.*\b(dispon[ií]ve[ei]s|existentes|tem|quais)\b"
            r"|\b(quais|que)\b.*\bmodelos?\b"
            r"|\bmodelos?\s+dispon[ií]ve[ei]s\b",
            baixo,
        ):
            return {"nome": "listar_modelos", "args": {}}
        # 3) "andamento / como está" → consultar_andamento.
        if re.search(
            r"\b(andamento|como est[aá]|o que est[aá] acontecendo|"
            r"como vai|status)\b",
            baixo,
        ):
            return {"nome": "consultar_andamento", "args": {}}
        # 4) "enviar arquivo / anexar" → solicitar_arquivo.
        if re.search(
            r"\b(enviar|anexar|mandar|subir|envia|anexa|manda)\b[^.!?]{0,40}"
            r"\b(arquivo|planilha|documento|tabela|texto|refer[eê]ncias?)\b"
            r"|\b(arquivo|planilha|documento|tabela)\b[^.!?]{0,40}"
            r"\b(enviar|anexar|mandar|subir|envia|anexa|manda)\b",
            baixo,
        ):
            return {
                "nome": "solicitar_arquivo",
                "args": {"motivo": "Envie o arquivo ou cole o texto."},
            }
        return None

    async def _chamar_ferramenta(self, ferramenta: dict) -> None:
        """Chama o ``_handle_tool_call`` herdado com um tool call falso."""
        nome = str(ferramenta.get("nome") or "")
        args = dict(ferramenta.get("args") or {})
        chamada = SimpleNamespace(function_calls=[SimpleNamespace(
            name=nome, args=args, id=f"local_{uuid.uuid4().hex[:10]}",
        )])
        try:
            await self._handle_tool_call(self._adapter, chamada)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Falha ao executar a ferramenta %s", nome)
            await self._send_json({
                "type": "tool", "name": nome, "status": "blocked",
                "message": f"⚠️ Não foi possível usar a ferramenta {nome}: {exc}",
            })

    # ── fala da assistente ───────────────────────────────────────────────
    async def _falar(self, texto: str) -> None:
        """Transcrição em pedaços + TTS por pedaço + ``audio`` em chunks.

        ``_falando`` cobre a fala INTEIRA (inclusive a síntese, que é a parte
        lenta): se o usuário começar a falar nesse intervalo, o barge-in
        interrompe antes de o áudio sair.
        """
        self._falando = True
        try:
            for pedaco in dividir_para_fala(texto):
                if self._closed or self._interromper:
                    logger.info("Fala interrompida antes de sintetizar o pedaço.")
                    return
                await self._send_json({
                    "type": "transcript", "role": "assistant", "text": pedaco,
                })
                loop = asyncio.get_running_loop()
                try:
                    wav = await loop.run_in_executor(None, self._sintetizar, pedaco)
                except Exception as exc:  # noqa: BLE001
                    logger.exception("Falha no TTS local")
                    await self._send_json({
                        "type": "tool", "name": "lfm3", "status": "blocked",
                        "message": f"⚠️ Não foi possível sintetizar a fala: {exc}",
                    })
                    continue
                if self._closed or self._interromper:
                    logger.info("Fala interrompida durante a síntese (barge-in).")
                    return
                pcm, taxa = wav_para_pcm16(wav)
                if not pcm:
                    continue
                if taxa and taxa != TAXA_SAIDA:
                    pcm = _reamostrar(pcm, taxa, TAXA_SAIDA)
                await self._emitir_audio(pcm)
        finally:
            self._falando = False

    def _sintetizar(self, texto: str) -> bytes:
        return self.engine_local.synthesize(
            texto,
            language=IDIOMA_MOTOR.get(self.options.get("language"), "Portuguese"),
            gender=GENERO_MOTOR.get(self.options.get("gender"), "female"),
        )

    async def _emitir_audio(self, pcm: bytes) -> None:
        """Envia o PCM16 em pedaços de 200 ms (para a página tocar em fila)."""
        if not pcm:
            return
        for inicio in range(0, len(pcm), PEDACO_AUDIO_BYTES):
            if self._closed or self._interromper:
                logger.info("Envio de áudio interrompido (barge-in).")
                return
            pedaco = pcm[inicio:inicio + PEDACO_AUDIO_BYTES]
            await self._send_json({
                "type": "audio",
                "data": base64.b64encode(pedaco).decode("ascii"),
                "rate": TAXA_SAIDA,
            })
            # Devolve o controle ao loop entre os pedaços: é assim que o
            # upstream enxerga a fala do usuário e interrompe a tempo.
            await asyncio.sleep(0)


def _opcoes_lfm3(options: dict | None) -> dict:
    """Normaliza as opções para o motor local (modelo e gênero fixos)."""
    bruto = dict(options or {})
    bruto["engine"] = "lfm3"
    if "lang" not in bruto and bruto.get("language"):
        bruto["lang"] = bruto["language"]
    genero = bruto.get("gender") or bruto.get("voice")
    if genero:
        bruto["gender"] = str(genero).strip()
    return normalize_live_options(bruto)


__all__ = [
    "EnergyVAD",
    "LocalLiveSession",
    "LocalSessionAdapter",
    "ResultadoVAD",
    "dividir_para_fala",
    "gravar_wav",
    "parse_resposta",
    "status_local",
    "wav_para_pcm16",
]
